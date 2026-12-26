import CryptoKit
import Foundation
import MusterPairing
import MusterRemote
import Observation

private struct MailboxCheckpoint: Codable {
    var cursor: Int64 = 0
    var admission = ReadingAdmissionState()
    var envelopes: [String: Data]?

    static func url(for device: String) throws -> URL {
        let support = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                   appropriateFor: nil, create: true)
        return support.appendingPathComponent("muster-mailbox-" + device + ".json")
    }

    static func load(_ record: ReadOnlyEnrollment) throws -> Self {
        guard record.hasCheckpoint else { return Self() }
        return try JSONDecoder().decode(Self.self, from: Data(contentsOf: url(for: record.device.deviceId)))
    }

    func save(_ device: String) throws {
        var file = try Self.url(for: device)
        try JSONEncoder().encode(self).write(to: file, options: [.atomic, .completeFileProtection])
        var flags = URLResourceValues()
        flags.isExcludedFromBackup = true
        try file.setResourceValues(flags)
    }
}

@MainActor @Observable
final class ReadOnlyConnection {
    private(set) var enrolled = false
    private(set) var busy = false
    private(set) var status = ""
    private(set) var comparison = ""
    private var generation = UUID()
    private var coordinator: RemoteSyncCoordinator?
    private var checkpointNeedsSave = false
    private let loadEnrollment: () throws -> ReadOnlyEnrollment?
    private var confirmedUnpaired = false

    init(loadEnrollment: @escaping () throws -> ReadOnlyEnrollment? = ReadOnlyEnrollment.load) {
        self.loadEnrollment = loadEnrollment
    }

    // Only this app can add the record.  A locked Keychain must still be retried.
    private func existingEnrollment() throws -> ReadOnlyEnrollment? {
        let record = try loadEnrollment()
        confirmedUnpaired = record == nil && !enrolled
        if confirmedUnpaired { status = "" }
        return record
    }

    func enroll(_ code: PairingPayload, name: String, store: CompanionStore) async {
        guard !busy, !enrolled else { return }
        do {
            guard try ReadOnlyEnrollment.load() == nil else { throw EnrollmentError.replaced }
            let record = try ReadOnlyEnrollment.prepare(code, name: name)
            try record.save(new: true)
            show(record)
            await store.disconnect()
            await refresh(store)
        } catch {
            status = "Enrollment could not start.  Unlock this device and check that Face ID or Touch ID is set up."
        }
    }

    func restore(_ store: CompanionStore) async {
        do {
            guard let record = try existingEnrollment() else { return }
            show(record)
            // Re-open this device's last accepted readings under its retained owner list.
            if coordinator == nil, !busy, record.wasAdmitted, let bytes = record.heldTrust,
               let held = try? SignedTrustList.parse(Array(bytes)), Self.admitted(record, by: held) {
                let run = generation
                busy = true
                defer { if generation == run { busy = false } }
                try await startCoordinator(for: record, trust: held, store: store)
            }
        } catch {
            status = "Unlock this device to read its enrollment."
        }
    }

    private func show(_ record: ReadOnlyEnrollment) {
        confirmedUnpaired = false
        enrolled = true
        comparison = record.device.comparisonFingerprint
    }

    func forget(_ store: CompanionStore) async {
        let device = try? ReadOnlyEnrollment.load()?.device.deviceId
        do {
            try ReadOnlyEnrollment.remove()
        } catch {
            status = "Unlock this device to remove its enrollment."
            return
        }
        generation = UUID()
        coordinator = nil
        checkpointNeedsSave = false
        confirmedUnpaired = true
        enrolled = false
        busy = false
        comparison = ""
        status = ""
        store.refreshHandler = nil
        if let device, let file = try? MailboxCheckpoint.url(for: device) {
            try? FileManager.default.removeItem(at: file)
        }
        await store.disconnect()
    }

    func refresh(_ store: CompanionStore) async {
        guard !confirmedUnpaired, !busy, !store.samplePreviewActive else { return }
        let run = generation
        busy = true
        defer { if generation == run { busy = false } }
        do {
            guard var record = try existingEnrollment() else { return }
            show(record)
            store.refreshHandler = { [weak self, weak store] _ in
                if let self, let store { await self.refresh(store) }
            }
            let transport = TLSReadingTransport(base: record.hub, deviceID: record.device.deviceId)
            if record.pendingInvite != nil {
                try await Self.redeem(record, transport: transport)
                guard generation == run else { return }
                record.pendingInvite = nil
                try record.save()
            }
            let current: SignedTrustList
            if let coordinator {
                _ = try await coordinator.syncTrustChain()
                guard let held = coordinator.trustSync.held else { throw EnrollmentError.invalidReply }
                current = held
            } else {
                let response = try await Self.wire(for: record).fetchLatestTrustChain()
                guard case .ok(let blob, _) = response else { throw EnrollmentError.invalidReply }
                let retained = try record.heldTrust.map { try SignedTrustList.parse(Array($0)) }
                var sync = try TrustChainSync(context: Self.context(owner: record.owner), held: retained)
                _ = try sync.applyChainBytes(Array(blob.blob))
                guard let held = sync.held else { throw EnrollmentError.invalidReply }
                current = held
            }
            guard generation == run else { return }
            let heldBytes = try Data(current.canonicalEntryBytes())
            let admitted = Self.admitted(record, by: current)
            if heldBytes != record.heldTrust || (admitted && !record.wasAdmitted) {
                record.heldTrust = heldBytes
                if admitted { record.wasAdmitted = true }
                try record.save()
            }
            guard admitted else {
                coordinator = nil
                if record.wasAdmitted || current.body.closed {
                    await store.disconnect()
                    guard generation == run else { return }
                    status = "The owner's trust list no longer permits readings on this device."
                } else {
                    status = "Waiting for approval on your Mac.  Compare the full device fingerprint there."
                }
                return
            }
            if coordinator == nil {
                try await startCoordinator(for: record, trust: current, store: store)
            }
            guard generation == run else { return }
            guard let coordinator else { throw EnrollmentError.unavailable }
            let previousCursor = coordinator.envelopeCursor
            let result = try await coordinator.pollEnvelopes()
            guard generation == run else { return }
            checkpointNeedsSave = checkpointNeedsSave || !record.hasCheckpoint || previousCursor != result.cursor
            if checkpointNeedsSave {
                try MailboxCheckpoint(cursor: result.cursor, admission: coordinator.exportAdmissionState(),
                                      envelopes: coordinator.currentHealthEnvelopes)
                    .save(record.device.deviceId)
                if !record.hasCheckpoint {
                    record.hasCheckpoint = true
                    try record.save()
                }
                checkpointNeedsSave = false
            }
            if result.rejectedCount > 0 {
                status = "Connected.  Some mailbox entries were outside the accepted readings."
            } else {
                status = store.snapshot.connection == .reported
                    ? "Connected for read-only health and seat status."
                    : "Connected.  Waiting for the first verified reading."
            }
        } catch {
            guard generation == run, !Task.isCancelled else { return }
            if case HubWireError.serverRefusal(statusCode: 404, code: _) = error {
                status = "Waiting for a published trust list or device mailbox."
            } else {
                status = "Could not verify or retrieve the latest readings.  Check the connection and try again."
            }
        }
    }

    private static func admitted(_ record: ReadOnlyEnrollment, by list: SignedTrustList) -> Bool {
        !list.body.closed && list.body.devices.contains(where: record.device.matches)
    }

    private static func wire(for record: ReadOnlyEnrollment) throws -> HubWireClient {
        let bearer = record.readBearer
        return try HubWireClient(baseURL: record.hub, bearerTokenProvider: { bearer },
                                 transport: TLSReadingTransport(base: record.hub, deviceID: record.device.deviceId))
    }

    private func startCoordinator(for record: ReadOnlyEnrollment, trust: SignedTrustList,
                                  store: CompanionStore) async throws {
        let checkpoint = try MailboxCheckpoint.load(record)
        let expectedID = record.device.deviceId
        guard let session = try RemoteSyncCoordinator(
            store: store, deviceId: expectedID, wireClient: Self.wire(for: record),
            trustContext: Self.context(owner: record.owner), initialTrustList: trust,
            readingPrivateKeyProvider: {
                guard let unlocked = try ReadOnlyEnrollment.load(), unlocked.device.deviceId == expectedID else {
                    throw EnrollmentError.unavailable
                }
                return try P256.KeyAgreement.PrivateKey(rawRepresentation: unlocked.readingScalar)
            },
            notificationPrivateKeyProvider: { throw EnrollmentError.scope },
            envelopeCursor: checkpoint.cursor, admissionState: checkpoint.admission, healthAndSeatsOnly: true
        ) else { throw EnrollmentError.unavailable }
        coordinator = session
        try await session.restoreHealthEnvelopes(checkpoint.envelopes ?? [:])
    }

    private static func context(owner: String) throws -> OwnerTrustContext {
        let key = try P256PublicKeySPKI(base64url: owner)
        let history = try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: key, toSHA256: nil, toVersion: nil)
        ])
        return try OwnerTrustContext(pin: OwnerPin(ownerKey: key), history: history)
    }

    static func redeem(_ record: ReadOnlyEnrollment, transport: any HubHTTPTransport) async throws {
        struct Registration: Encodable {
            let device: ReadOnlyEnrollment.PublicDevice
            let readTokenSHA256: String
        }
        struct Confirmation: Decodable { let ok: Bool; let deviceId: String }
        guard let invite = record.pendingInvite else { throw EnrollmentError.invalidReply }
        let digest = Hex.encode(Array(SHA256.hash(data: Data(record.readBearer.utf8))))
        let registration = Registration(device: record.device, readTokenSHA256: digest)
        let reply = try await transport.send(HubHTTPRequest(
            method: "POST", url: record.hub.appendingPathComponent("v1/pairings/redeem"),
            headers: ["Authorization": "Bearer " + invite, "Content-Type": "application/json"],
            body: try JSONEncoder().encode(registration)
        ))
        guard reply.statusCode == 200 else { throw EnrollmentError.invalidReply }
        let answer = try JSONDecoder().decode(Confirmation.self, from: reply.body)
        guard answer.ok, answer.deviceId == record.device.deviceId else { throw EnrollmentError.invalidReply }
    }
}
