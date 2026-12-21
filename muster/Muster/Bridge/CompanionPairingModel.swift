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
    private(set) var hubConfirmed = false
    private(set) var lastPublished: Date?
    private(set) var message = ""
    private var refresh: Task<Void, Never>?
    private var expiry: Task<Void, Never>?
    private var restored = false
    typealias Session = (CompanionRelay, any CompanionEnrollment)
    private var session: Session?
    private let loadSession: @Sendable (Bool) throws -> Session
    private let readReports: @Sendable () -> MacReportContents
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard,
         loadSession: @escaping @Sendable (Bool) throws -> Session = { try CompanionPairingModel.liveSession(create: $0) },
         readReports: @escaping @Sendable () -> MacReportContents = { MacReportReader().healthAndSeats() }) {
        self.defaults = defaults
        self.loadSession = loadSession
        self.readReports = readReports
    }

    nonisolated static func liveSession(create: Bool) throws -> Session {
        let hub = try CompanionRelay.provisioned()
        if let held = try CompanionOwner.load() {
            guard held.origin == hub.origin, held.serverPublisher == hub.serverPublisher else {
                throw PairingFailure.trustConflict
            }
            return (hub, held)
        }
        guard create else { throw PairingFailure.notEnrolled }
        return (hub, try CompanionOwner.create(origin: hub.origin, serverPublisher: hub.serverPublisher))
    }

    func restore() async {
        guard !restored else { return }
        restored = true
        let saved = BridgeSettingsStore(defaults: defaults).load()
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
            defaults.set(false, forKey: BridgeSettingsKeys.enabled)
            refresh?.cancel()
            refresh = nil
            hideCode()
            pending = []
            session = nil
            message = "Publishing from this Mac is off.  Device approvals and server settings are unchanged."
        }
    }

    private func start(create: Bool) async {
        await perform {
            let setup = try await Task.detached { [loadSession] in try loadSession(create) }.value
            hubAddress = setup.0.origin.absoluteString
            try display(setup.1)
            hubConfirmed = false
            session = setup
            enabled = true
            defaults.set(true, forKey: BridgeSettingsKeys.enabled)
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

    private func display(_ owner: any CompanionEnrollment) throws {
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
                try await confirm(hub, owner.verifiedEntry(), allowInitialUpload: true)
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
            let signed = try await Task.detached { () throws -> any CompanionEnrollment in
                try owner.approving(candidate)
            }.value
            session = (hub, signed)
            hideCode()
            pending = []
            try display(signed)
            try await confirm(hub, signed.verifiedEntry(), allowInitialUpload: true)
            try await sendReports(hub, signed)
        }
    }

    func publish() async {
        guard enabled, let (hub, owner) = session, owner.firstEntry != nil else { return }
        await perform { try await sendReports(hub, owner) }
    }

    private func confirm(_ hub: CompanionRelay, _ entry: SignedTrustList, allowInitialUpload: Bool) async throws {
        do {
            try await hub.confirm(entry, allowInitialUpload: allowInitialUpload, markReviewed: !hubConfirmed)
            hubConfirmed = true
        } catch {
            hubConfirmed = false
            throw error
        }
    }

    private func sendReports(_ hub: CompanionRelay, _ owner: any CompanionEnrollment) async throws {
            let entry = try owner.verifiedEntry()
            try await confirm(hub, entry, allowInitialUpload: false)
            let now = Date()
            let reports = await Task.detached { [readReports] in
                MacReadingProjections.build(from: readReports(), now: now)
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
            defaults.set(now, forKey: BridgeSettingsKeys.lastPublishAt)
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
