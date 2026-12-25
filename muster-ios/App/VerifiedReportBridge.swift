import CryptoKit
import Foundation
import MusterKit
import MusterRemote

/// Bridges authenticated `MusterRemote` reading envelopes into `CompanionStore` while
/// enforcing pinned-key verification, HPKE decryption, and replay protection.
///
/// No network client or background polling is activated here; Release builds remain
/// disconnected until an explicit, owner-approved transport establishes a session.
@MainActor
final class VerifiedReportBridge {
    static let healthSources: [ReadingHost: Set<String>] = [
        .server: ["server-status", "eavesdropper-status"],
        .mac: ["place-summary", "fleet-services", "seat-activity", "mac-agents", "worker-health", "doctor-report"]
    ]

    private var guardState: ReadingAdmissionGuard
    private(set) var currentHealthEnvelopes = [String: Data]()
    private let session: UUID
    private weak var store: CompanionStore?

    init?(
        store: CompanionStore,
        deviceId: String,
        appliedTrustList: SignedTrustList,
        minimumTrustListVersion: Int64 = 1,
        admissionState: ReadingAdmissionState = ReadingAdmissionState()
    ) throws {
        // Validate and construct the admission guard before mutating store session state
        // so an invalid deviceId never strands `CompanionStore.reportSession`.
        let admissionGuard = try ReadingAdmissionGuard(
            deviceId: deviceId,
            appliedTrustList: appliedTrustList,
            minimumTrustListVersion: minimumTrustListVersion,
            state: admissionState
        )
        guard let session = store.startReportSession() else { return nil }
        self.guardState = admissionGuard
        self.session = session
        self.store = store
    }

    func updateTrustList(_ trustList: SignedTrustList) {
        guardState.updateTrustList(trustList)
    }

    func exportAdmissionState() -> ReadingAdmissionState {
        guardState.exportState()
    }

    /// Verifies, opens, replay-checks, and delivers one raw `muster-reading/1` envelope
    /// into `CompanionStore.receiveVerifiedReport`, preserving exact microsecond strings.
    /// Watermarks and seen digests commit only after `CompanionStore` accepts the reading.
    func ingest(
        envelopeBytes: [UInt8],
        readingPrivateKey: P256.KeyAgreement.PrivateKey,
        now: Date, healthAndSeatsOnly: Bool = false, restoring: Bool = false
    ) async throws {
        guard let store else { throw PublishedReadingError.unsupported }
        var candidateGuard = try restoring ? ReadingAdmissionGuard(
            deviceId: guardState.deviceId, appliedTrustList: guardState.appliedTrustList,
            minimumTrustListVersion: guardState.minimumTrustListVersion
        ) : guardState
        let opened = try candidateGuard.admit(
            envelopeBytes: envelopeBytes,
            readingPrivateKey: readingPrivateKey,
            now: now
        )
        if healthAndSeatsOnly && Self.healthSources[opened.host]?.contains(opened.source) != true {
            throw PublishedReadingError.unsupported
        }
        let key = opened.host.rawValue + "|" + opened.source
        if restoring {
            // Each approved health source has a single, unpartitioned watermark.
            guard healthAndSeatsOnly,
                  guardState.exportState().highWaterMicroseconds[key + "|"] == opened.collectedAt.epochMicroseconds
            else { throw PublishedReadingError.superseded }
        }
        let metadata = try PublishedReadingMetadata(
            host: opened.host.rawValue,
            source: opened.source,
            schema: Int(opened.schema),
            collectedAt: opened.collectedAt.text,
            publishedAt: opened.publishedAt.text
        )
        try await store.receiveVerifiedReport(
            session: session,
            metadata: metadata,
            payload: Data(opened.plaintext),
            now: now, cacheProjection: !healthAndSeatsOnly, restored: restoring
        )
        if !restoring { guardState = candidateGuard }
        if healthAndSeatsOnly { currentHealthEnvelopes[key] = Data(envelopeBytes) }
    }
}
