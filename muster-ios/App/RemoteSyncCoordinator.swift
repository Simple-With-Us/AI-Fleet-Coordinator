import CryptoKit
import Foundation
import MusterKit
import MusterRemote

/// Summary of one explicit poll cycle against the Muster Hub.
struct RemotePollSummary: Equatable {
    let readingsAccepted: Int
    let attentionEvents: [AttentionEventPayload]
    let latestWidgetSummary: WidgetSummaryPayload?
    let heartbeatAssessment: HeartbeatTrustAssessment?
    let rejectedCount: Int
    let cursor: Int64
}

/// Default-off remote sync coordinator composing `HubWireClient`, `TrustChainSync`,
/// `VerifiedReportBridge`, `NotificationEventDeduplicator`, and `HubActionBridge`.
///
/// Nothing in `MusterIOSApp` instantiates or starts this coordinator automatically; Release
/// builds stay `.disconnected` until an explicit, owner-approved transport connects.
@MainActor
final class RemoteSyncCoordinator {

    let deviceId: String
    let executorId: String?
    let wireClient: HubWireClient
    private(set) var actionBridge: HubActionBridge?
    private let readingPrivateKeyProvider: @Sendable () throws -> P256.KeyAgreement.PrivateKey
    private let notificationPrivateKeyProvider: @Sendable () throws -> P256.KeyAgreement.PrivateKey
    private let reportBridge: VerifiedReportBridge
    private let healthAndSeatsOnly: Bool

    private(set) var trustSync: TrustChainSync
    private(set) var eventDeduplicator: NotificationEventDeduplicator
    private(set) var shownWidgetSummary: WidgetSummaryPayload?
    private(set) var envelopeCursor: Int64
    private(set) var envelopeETag: String?
    private(set) var trustChainETag: String?

    init?(
        store: CompanionStore,
        deviceId: String,
        executorId: String? = nil,
        wireClient: HubWireClient,
        trustContext: OwnerTrustContext,
        initialTrustList: SignedTrustList,
        readingPrivateKeyProvider: @escaping @Sendable () throws -> P256.KeyAgreement.PrivateKey,
        notificationPrivateKeyProvider: @escaping @Sendable () throws -> P256.KeyAgreement.PrivateKey,
        envelopeCursor: Int64 = 0,
        admissionState: ReadingAdmissionState = ReadingAdmissionState(),
        seenAttentionEvents: [String: Int64] = [:],
        healthAndSeatsOnly: Bool = false
    ) throws {
        guard !healthAndSeatsOnly || executorId == nil else { return nil }
        self.healthAndSeatsOnly = healthAndSeatsOnly
        let actionBridge = try Self.makeActionBridge(
            trustList: initialTrustList,
            wireClient: wireClient,
            deviceId: deviceId,
            executorId: executorId,
            readingPrivateKeyProvider: readingPrivateKeyProvider
        )
        guard let reportBridge = try VerifiedReportBridge(
            store: store,
            deviceId: deviceId,
            appliedTrustList: initialTrustList,
            minimumTrustListVersion: 1,
            admissionState: admissionState
        ) else {
            return nil
        }
        self.deviceId = deviceId
        self.executorId = executorId
        self.wireClient = wireClient
        self.actionBridge = actionBridge
        self.readingPrivateKeyProvider = readingPrivateKeyProvider
        self.notificationPrivateKeyProvider = notificationPrivateKeyProvider
        self.reportBridge = reportBridge
        self.trustSync = TrustChainSync(context: trustContext, held: initialTrustList)
        self.eventDeduplicator = NotificationEventDeduplicator(seenEvents: seenAttentionEvents)
        self.envelopeCursor = max(0, envelopeCursor)
    }

    /// Fetches `/v1/trust-chains/latest` conditionally and advances the held trust list and
    /// `VerifiedReportBridge` atomically if a verified newer list is present.
    func syncTrustChain() async throws -> TrustChainSyncOutcome {
        let response = try await wireClient.fetchLatestTrustChain(ifNoneMatch: trustChainETag)
        switch response {
        case .notModified(let etag):
            if let etag { trustChainETag = etag }
            guard let held = trustSync.held else {
                throw TrustChainSyncError.noHeldTrustList
            }
            return .upToDate(version: held.body.version)
        case .ok(let blob, let etag):
            var candidateSync = trustSync
            let outcome = try candidateSync.applyChainBytes(Array(blob.blob))
            guard let updated = candidateSync.held else { throw TrustChainSyncError.noHeldTrustList }
            let updatedActionBridge = try Self.makeActionBridge(
                trustList: updated, wireClient: wireClient, deviceId: deviceId,
                executorId: executorId, readingPrivateKeyProvider: readingPrivateKeyProvider
            )
            trustSync = candidateSync
            actionBridge = updatedActionBridge
            reportBridge.updateTrustList(updated)
            if let etag { trustChainETag = etag }
            return outcome
        }
    }

    private static func makeActionBridge(
        trustList: SignedTrustList, wireClient: HubWireClient, deviceId: String,
        executorId: String?,
        readingPrivateKeyProvider: @escaping @Sendable () throws -> P256.KeyAgreement.PrivateKey
    ) throws -> HubActionBridge? {
        guard let executorId, !trustList.body.closed,
              trustList.body.devices.contains(where: { $0.deviceId == deviceId }),
              let executorKey = trustList.body.services.key(.serverExecutorAgreement) else {
            return nil
        }
        return try HubActionBridge(
            wireClient: wireClient, deviceId: deviceId, executorId: executorId,
            executorAgreementPublicKey: executorKey, readingPrivateKeyProvider: readingPrivateKeyProvider
        )
    }

    /// Pulls new envelopes from `/v1/envelopes/<deviceId>`, authenticates and routes each
    /// contract (`muster-reading/1`, `muster-pub/1`, `muster-attention-event/1`,
    /// `muster-widget-summary/1`), and advances the cursor only after the batch completes.
    func pollEnvelopes(now: Date = Date(), waitSeconds: Int = 0) async throws -> RemotePollSummary {
        guard let heldTrustList = trustSync.held else {
            throw TrustChainSyncError.noHeldTrustList
        }
        let response = try await wireClient.fetchEnvelopes(
            deviceId: deviceId,
            since: envelopeCursor,
            waitSeconds: waitSeconds,
            ifNoneMatch: envelopeETag
        )
        switch response {
        case .notModified(let etag):
            if let etag { envelopeETag = etag }
            return RemotePollSummary(
                readingsAccepted: 0,
                attentionEvents: [],
                latestWidgetSummary: nil,
                heartbeatAssessment: nil,
                rejectedCount: 0,
                cursor: envelopeCursor
            )
        case .ok(let batch, let etag):
            let readingKey = try readingPrivateKeyProvider()
            var readingsAccepted = 0
            var acceptedEvents = [AttentionEventPayload]()
            var latestWidget: WidgetSummaryPayload?
            var latestHeartbeat: HeartbeatTrustAssessment?
            var rejectedCount = 0

            for stored in batch.envelopes {
                let rawBytes = Array(stored.blob)
                let kind = Self.peekEnvelopeKind(rawBytes)
                if healthAndSeatsOnly && kind != .reading {
                    rejectedCount += 1
                    continue
                }
                switch kind {
                case .reading:
                    do {
                        try await reportBridge.ingest(
                            envelopeBytes: rawBytes,
                            readingPrivateKey: readingKey,
                            now: now, healthAndSeatsOnly: healthAndSeatsOnly
                        )
                        readingsAccepted += 1
                    } catch {
                        rejectedCount += 1
                    }
                case .heartbeat:
                    do {
                        latestHeartbeat = try trustSync.assessHeartbeat(rawBytes)
                    } catch {
                        rejectedCount += 1
                    }
                case .attentionEvent:
                    do {
                        let event = try AttentionEventEnvelope.open(
                            rawBytes,
                            expectedDeviceId: deviceId,
                            notificationPrivateKey: notificationPrivateKeyProvider(),
                            appliedTrustList: heldTrustList,
                            now: now
                        )
                        if eventDeduplicator.recordIfNew(event.eventId, now: now) {
                            acceptedEvents.append(event)
                        }
                    } catch {
                        rejectedCount += 1
                    }
                case .widgetSummary:
                    do {
                        let widget = try WidgetSummaryEnvelope.open(
                            rawBytes,
                            expectedDeviceId: deviceId,
                            notificationPrivateKey: notificationPrivateKeyProvider(),
                            appliedTrustList: heldTrustList,
                            now: now
                        )
                        guard eventDeduplicator.recordIfNew(widget.eventId, now: now) else {
                            continue
                        }
                        // Keep a widget summary only when it is strictly newer than both
                        // the currently shown summary and any earlier item in this batch.
                        let baseline = latestWidget ?? shownWidgetSummary
                        if let baseline,
                           widget.collectedAt.epochMicroseconds <= baseline.collectedAt.epochMicroseconds {
                            continue
                        }
                        latestWidget = widget
                    } catch {
                        rejectedCount += 1
                    }
                case .unknown:
                    rejectedCount += 1
                }
            }

            if let latestWidget {
                shownWidgetSummary = latestWidget
            }
            if batch.cursor > envelopeCursor {
                envelopeCursor = batch.cursor
            }
            if let etag { envelopeETag = etag }

            return RemotePollSummary(
                readingsAccepted: readingsAccepted,
                attentionEvents: acceptedEvents,
                latestWidgetSummary: latestWidget,
                heartbeatAssessment: latestHeartbeat,
                rejectedCount: rejectedCount,
                cursor: envelopeCursor
            )
        }
    }

    func exportAdmissionState() -> ReadingAdmissionState {
        reportBridge.exportAdmissionState()
    }

    var currentHealthEnvelopes: [String: Data] { reportBridge.currentHealthEnvelopes }

    func restoreHealthEnvelopes(_ envelopes: [String: Data], now: Date = Date()) async throws {
        let maximum = VerifiedReportBridge.healthSources.values.reduce(0) { $0 + $1.count }
        guard healthAndSeatsOnly, envelopes.count <= maximum else { throw PublishedReadingError.unsupported }
        if envelopes.isEmpty { return }
        let key = try readingPrivateKeyProvider()
        for bytes in envelopes.values {
            // A previously accepted publisher key can have rotated.  Omit that source
            // until its replacement reading arrives under the current owner list.
            try? await reportBridge.ingest(envelopeBytes: Array(bytes), readingPrivateKey: key,
                                           now: now, healthAndSeatsOnly: true, restoring: true)
        }
    }

    private enum EnvelopeKind {
        case reading
        case heartbeat
        case attentionEvent
        case widgetSummary
        case unknown
    }

    private static func peekEnvelopeKind(_ bytes: [UInt8]) -> EnvelopeKind {
        guard bytes.count <= ReadingEnvelope.maximumBytes,
              let root = try? CanonicalParser.parse(bytes),
              let members = try? root.requireObject() else {
            return .unknown
        }
        let keys = Set(members.map(\.key))
        guard keys.count == members.count else { return .unknown }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        if let contract = try? map["contract"]?.requireString() {
            switch contract {
            case ReadingEnvelope.contract: return .reading
            case AttentionEventEnvelope.contract: return .attentionEvent
            case WidgetSummaryEnvelope.contract: return .widgetSummary
            default: return .unknown
            }
        }
        if let proto = try? map["protocol"]?.requireString(), proto == PublisherHeartbeat.protocolName {
            return .heartbeat
        }
        return .unknown
    }
}
