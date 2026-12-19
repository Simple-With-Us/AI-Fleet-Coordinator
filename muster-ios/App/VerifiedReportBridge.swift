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

    private var guardState: ReadingAdmissionGuard
    private let session: UUID
    private weak var store: CompanionStore?

    init?(
        store: CompanionStore,
        deviceId: String,
        appliedTrustList: SignedTrustList,
        minimumTrustListVersion: Int64 = 1,
        admissionState: ReadingAdmissionState = ReadingAdmissionState()
    ) throws {
        guard let session = store.startReportSession() else { return nil }
        self.guardState = try ReadingAdmissionGuard(
            deviceId: deviceId,
            appliedTrustList: appliedTrustList,
            minimumTrustListVersion: minimumTrustListVersion,
            state: admissionState
        )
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
    func ingest(
        envelopeBytes: [UInt8],
        readingPrivateKey: P256.KeyAgreement.PrivateKey,
        now: Date
    ) throws {
        guard let store else { throw PublishedReadingError.unsupported }
        let opened = try guardState.admit(
            envelopeBytes: envelopeBytes,
            readingPrivateKey: readingPrivateKey,
            now: now
        )
        let metadata = try PublishedReadingMetadata(
            host: opened.host.rawValue,
            source: opened.source,
            schema: Int(opened.schema),
            collectedAt: opened.collectedAt.text,
            publishedAt: opened.publishedAt.text
        )
        try store.receiveVerifiedReport(
            session: session,
            metadata: metadata,
            payload: Data(opened.plaintext),
            now: now
        )
    }
}
