import Foundation
import MusterRemote
import Observation

@MainActor @Observable
final class CompanionPairingModel {
    private(set) var enabled = false
    private(set) var busy = false
    private(set) var hubAddress = ""
    private(set) var ownerFingerprint = ""
    private(set) var code: Data?
    private(set) var expires: Date?
    private(set) var pending: [CompanionCandidate] = []
    private(set) var paired: [BridgePairedDevice] = []
    private(set) var lastPublished: Date?
    private(set) var message = ""
    private var refresh: Task<Void, Never>?
    private var expiry: Task<Void, Never>?
    private var restored = false
    private var session: (CompanionRelay, CompanionOwner)?

    func restore() async {
        guard !restored else { return }
        restored = true
        let saved = BridgeSettingsStore().load()
        lastPublished = saved.lastPublishAt
        // Never bootstrap keys or initiate pairing based only on an older switch.
        if saved.isEnabled { await start(create: false) }
    }

    func setEnabled(_ on: Bool) async {
        guard !busy else { return }
        if on {
            await start(create: true)
        } else {
            enabled = false
            UserDefaults.standard.set(false, forKey: BridgeSettingsKeys.enabled)
            refresh?.cancel()
            refresh = nil
            hideCode()
            pending = []
            session = nil
            message = "Mac publishing stopped.  This does not revoke a trusted device or stop the server."
        }
    }

    private func start(create: Bool) async {
        await perform {
            let setup = try await Task.detached {
                let hub = try CompanionRelay.provisioned()
                let record: CompanionOwner
                if let held = try CompanionOwner.load() {
                    guard held.origin == hub.origin, held.serverPublisher == hub.serverPublisher else {
                        throw PairingFailure.trustConflict
                    }
                    record = held
                } else {
                    guard create else { throw PairingFailure.notEnrolled }
                    record = try CompanionOwner.create(origin: hub.origin, serverPublisher: hub.serverPublisher)
                }
                return (hub, record)
            }.value
            try display(setup.1)
            session = setup
            enabled = true
            UserDefaults.standard.set(true, forKey: BridgeSettingsKeys.enabled)
            message = paired.isEmpty ? "Create a code to pair your first device." : "Ready to check the signed list."
            refresh?.cancel()
            refresh = Task { [weak self] in
                while !Task.isCancelled {
                    if self?.paired.isEmpty == false { await self?.publish() }
                    do { try await Task.sleep(for: .seconds(300)) } catch { return }
                }
            }
        }
    }

    private func display(_ owner: CompanionOwner) throws {
        hubAddress = owner.origin.absoluteString
        ownerFingerprint = try DeviceKeyBundle.formatFingerprintForComparison(owner.ownerKey.fingerprintHex)
        paired = try owner.firstEntry == nil ? [] : owner.verifiedEntry().body.devices.map {
            BridgePairedDevice(deviceId: $0.deviceId, name: $0.name)
        }
    }

    func invite() async {
        guard enabled, let (hub, owner) = session, paired.isEmpty else { return }
        await perform {
            hideCode()
            let (bytes, end) = try await hub.invitation(owner: owner.ownerKey)
            code = bytes
            expires = end
            message = "Scan on your device, then compare both fingerprints before approving."
            expiry = Task { [weak self] in
                do { try await Task.sleep(for: .seconds(max(0, end.timeIntervalSinceNow))) } catch { return }
                self?.hideCode()
            }
        }
    }

    func hideCode() {
        expiry?.cancel()
        expiry = nil
        code = nil
        expires = nil
    }

    func reload() async {
        guard enabled, let (hub, owner) = session else { return }
        await perform {
            if owner.firstEntry != nil {
                try await hub.confirm(owner.verifiedEntry(), allowInitialUpload: true)
                message = "The hub has this Mac’s signed list."
            } else {
                pending = []
                pending = try await hub.candidates()
                message = pending.isEmpty ? "No devices are waiting for approval." : "Compare the full fingerprint with your device."
            }
        }
    }

    func approve(_ candidate: CompanionCandidate) async {
        guard enabled, let (hub, owner) = session, paired.isEmpty, pending.contains(candidate) else { return }
        await perform {
            guard try await hub.candidates().contains(candidate), try await hub.latest() == nil else {
                throw PairingFailure.trustConflict
            }
            let signed = try await Task.detached { try owner.approving(candidate) }.value
            session = (hub, signed)
            hideCode()
            pending = []
            try display(signed)
            try await hub.confirm(signed.verifiedEntry(), allowInitialUpload: true)
            message = "Approved for read-only health and seat reports."
            try await sendReports(hub, signed)
        }
    }

    func publish() async {
        guard enabled, let (hub, owner) = session, owner.firstEntry != nil else { return }
        await perform { try await sendReports(hub, owner) }
    }

    private func sendReports(_ hub: CompanionRelay, _ owner: CompanionOwner) async throws {
            let entry = try owner.verifiedEntry()
            try await hub.confirm(entry, allowInitialUpload: false)
            let now = Date()
            let reports = await Task.detached {
                MacReadingProjections.build(from: MacReportReader().healthAndSeats(), now: now)
            }.value
            let publisher = try MacReadingPublisher(trustList: entry, signingKey: owner.publisher)
            let uploader = MacReadingUploader(baseURL: hub.origin, transport: hub, bearerTokenProvider: { hub.token })
            guard let stamp = ReportTimestamp(text: SpecTime.format(Int64(now.timeIntervalSince1970))) else {
                throw PairingFailure.unexpected
            }
            guard !reports.isEmpty else { message = "No current Mac reports are available."; return }
            for report in reports {
                try Task.checkCancellation()
                guard ["mac-agents", "worker-health", "doctor-report"].contains(report.source) else {
                    throw PairingFailure.unexpected
                }
                try await uploader.upload(publisher.envelope(for: report, publishedAt: stamp))
            }
            lastPublished = now
            UserDefaults.standard.set(now, forKey: BridgeSettingsKeys.lastPublishAt)
            message = "Sent encrypted Mac reports to your approved device."
    }

    private func perform(_ action: () async throws -> Void) async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        do { try await action() }
        catch is FleetSecretError { message = "The Mac needs its approved hub settings in Infisical." }
        catch PairingFailure.notEnrolled { message = "Turn on the bridge here to create your owner key." }
        catch PairingFailure.trustConflict { message = "The signed list or server identity changed.  Publishing paused." }
        catch PairingFailure.unavailable { message = "Unlock this Mac and check Touch ID and Keychain access." }
        catch { message = "Couldn’t confirm the request.  Check the hub and refresh before trying again." }
    }
}
