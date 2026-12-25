import Foundation
import MusterKit
@testable import MusterIOS
@testable import MusterRemote
import XCTest

private struct TestHub: HubHTTPTransport {
    let responses: [String: Data]

    func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
        guard request.method == "GET", let body = responses[request.url.path] else {
            throw URLError(.unsupportedURL)
        }
        return HubHTTPResponse(statusCode: 200, body: body)
    }
}

@MainActor
final class RemoteSyncCoordinatorTests: XCTestCase {
    private let keys = DeviceKeyBundle.generate()
    private let owner = P256SigningKey()
    private let publisher = P256SigningKey()
    private let macPublisher = P256SigningKey()
    private let timeText = "2026-12-17T12:00:00Z"

    private func list(executor: P256PublicKeySPKI?, previous: SignedTrustList? = nil,
                      closed: Bool = false) throws -> SignedTrustList {
        let services = try TrustListServices(keys: [
            .macPublisher: macPublisher.publicKey, .macExecutor: nil, .macAgreement: nil,
            .serverPublisher: publisher.publicKey, .serverExecutor: nil,
            .serverExecutorAgreement: executor, .serverHelper: nil
        ])
        let body = try TrustListBody(
            version: (previous?.body.version ?? 0) + 1, previousSHA256: previous?.bodyHashHex,
            issuedAt: XCTUnwrap(SpecTime(text: timeText)), ownerKey: owner.publicKey,
            closed: closed, devices: closed ? [] : [keys.makeTrustListDevice(name: "Test Device")],
            services: services, reopenTag: nil
        )
        let bytes = try body.toCanonicalValue().canonicalBytes()
        var countersignatures = [TrustListCountersignature]()
        if previous != nil && !closed {
            countersignatures.append(try TrustListCountersignature(
                deviceId: keys.deviceId,
                signature: keys.approvalKey.sign(MusterMessagePrefix.countersignature + bytes)
            ))
        }
        return try SignedTrustList(body: body, ownerSignature: owner.sign(MusterMessagePrefix.trustList + bytes),
                                   countersignatures: countersignatures)
    }

    private func session(_ initial: SignedTrustList, executor: String?, responses: [String: Data],
                         healthAndSeatsOnly: Bool = false, admission: ReadingAdmissionState = ReadingAdmissionState())
        async throws -> (CompanionStore, RemoteSyncCoordinator) {
        let store = CompanionStore(
            defaults: try XCTUnwrap(UserDefaults(suiteName: UUID().uuidString)),
            receiptArchiveURL: FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString),
            snapshotCache: FileSnapshotCache(url: nil)
        )
        await store.disconnect()
        let client = try HubWireClient(baseURL: XCTUnwrap(URL(string: "https://hub.invalid")),
                                       bearerTokenProvider: { "test" }, transport: TestHub(responses: responses))
        let pin = try OwnerPin(ownerKey: owner.publicKey)
        let history = try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: owner.publicKey, toSHA256: nil, toVersion: nil)
        ])
        let coordinator = try XCTUnwrap(RemoteSyncCoordinator(
            store: store, deviceId: keys.deviceId, executorId: executor, wireClient: client,
            trustContext: OwnerTrustContext(pin: pin, history: history), initialTrustList: initial,
            readingPrivateKeyProvider: { [keys] in keys.readingKey },
            notificationPrivateKeyProvider: { [keys] in keys.notificationKey },
            admissionState: admission, healthAndSeatsOnly: healthAndSeatsOnly
        ))
        return (store, coordinator)
    }

    func testPublisherOnlySessionAcceptsSignedReading() async throws {
        let initial = try list(executor: nil)
        let time = try XCTUnwrap(ReportTimestamp(text: timeText))
        let report = """
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)","services":[]}
        """
        let reading = try ReadingEnvelope.seal(
            host: .server, source: "server-status", schema: 1, collectedAt: time, publishedAt: time,
            trustListVersion: 1, recipients: [(keys.deviceId, keys.readingPublicKey)],
            plaintext: Array(report.utf8), signingKey: publisher
        )
        let row: [String: Any] = ["id": 1, "created_at": timeText,
                                  "blob": try Data(reading.encodedBytes()).base64EncodedString()]
        let batch = try JSONSerialization.data(withJSONObject: ["envelopes": [row], "cursor": 1])
        let (store, coordinator) = try await session(initial, executor: "executor", responses: [
            "/v1/envelopes/\(try keys.deviceId)": batch
        ])
        XCTAssertNil(coordinator.actionBridge)
        let summary = try await coordinator.pollEnvelopes(now: time.date)
        XCTAssertEqual(summary.readingsAccepted, 1)
        XCTAssertEqual(summary.rejectedCount, 0)
        XCTAssertEqual(store.snapshot.connection, .reported)
        XCTAssertTrue(store.snapshot.allOffers.isEmpty)
    }

    func testVerifiedTrustChangesRevokeExecutorAccess() async throws {
        let executorKey = try DeviceKeyBundle.generate().readingPublicKey
        let initial = try list(executor: executorKey)
        for updated in [try list(executor: nil, previous: initial),
                        try list(executor: executorKey, previous: initial, closed: true)] {
            let chain = try CanonicalValue.object([
                .init(key: "chain", value: .array([updated.toCanonicalValue()]))
            ]).canonicalBytes()
            let response = try JSONSerialization.data(withJSONObject: [
                "id": 2, "created_at": timeText, "blob": Data(chain).base64EncodedString()
            ])
            let (_, coordinator) = try await session(initial, executor: "executor", responses: [
                "/v1/trust-chains/latest": response
            ])
            XCTAssertEqual(coordinator.actionBridge?.executorAgreementPublicKey, executorKey)
            _ = try await coordinator.syncTrustChain()
            XCTAssertEqual(coordinator.trustSync.held?.entryHashHex, updated.entryHashHex)
            XCTAssertNil(coordinator.actionBridge)
        }
        let (_, disabled) = try await session(initial, executor: nil, responses: [:])
        XCTAssertNil(disabled.actionBridge)
    }

    func testReadOnlyEnrollmentRejectsSignedReadingsOutsideHealthAndSeats() async throws {
        let initial = try list(executor: nil)
        let time = try XCTUnwrap(ReportTimestamp(text: timeText))
        let reading = try ReadingEnvelope.seal(
            host: .server, source: "ops-allowlist", schema: 1, collectedAt: time, publishedAt: time,
            trustListVersion: 1, recipients: [(keys.deviceId, keys.readingPublicKey)],
            plaintext: Array(#"{"schemaVersion":1}"#.utf8), signingKey: publisher
        )
        let row: [String: Any] = ["id": 1, "created_at": timeText,
                                  "blob": try Data(reading.encodedBytes()).base64EncodedString()]
        let batch = try JSONSerialization.data(withJSONObject: ["envelopes": [row], "cursor": 1])
        let (store, coordinator) = try await session(initial, executor: nil, responses: [
            "/v1/envelopes/\(try keys.deviceId)": batch
        ], healthAndSeatsOnly: true)
        let summary = try await coordinator.pollEnvelopes(now: time.date)
        XCTAssertEqual(summary.readingsAccepted, 0)
        XCTAssertEqual(summary.rejectedCount, 1)
        XCTAssertEqual(store.snapshot.connection, .disconnected)
        XCTAssertNil(coordinator.actionBridge)
    }

    func testReadOnlyRelaunchRebuildsAllSourcesWithoutResettingReplayState() async throws {
        let initial = try list(executor: nil)
        let time = try XCTUnwrap(ReportTimestamp(text: timeText))
        let reports = [
            ("server-status", """
             {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)",
              "services":[{"unit":"fleet.timer","scope":"user","activeState":"active"}]}
             """),
            ("eavesdropper-status", """
             {"schema":1,"generated_at":"\(timeText)","seats":[{"seat":"CODEX","connected":true}]}
             """)
        ]
        let rows: [[String: Any]] = try reports.enumerated().map { index, report in
            let envelope = try ReadingEnvelope.seal(
                host: .server, source: report.0, schema: 1, collectedAt: time, publishedAt: time,
                trustListVersion: 1, recipients: [(keys.deviceId, keys.readingPublicKey)],
                plaintext: Array(report.1.utf8), signingKey: publisher
            )
            return ["id": index + 1, "created_at": timeText,
                    "blob": try Data(envelope.encodedBytes()).base64EncodedString()]
        }
        let batch = try JSONSerialization.data(withJSONObject: ["envelopes": rows, "cursor": 2])
        let responses = ["/v1/envelopes/\(try keys.deviceId)": batch]
        let (firstStore, first) = try await session(initial, executor: nil, responses: responses, healthAndSeatsOnly: true)
        let summary = try await first.pollEnvelopes(now: time.date)
        XCTAssertEqual(summary.readingsAccepted, 2)
        let (nextStore, next) = try await session(initial, executor: nil, responses: responses, healthAndSeatsOnly: true,
                                                   admission: first.exportAdmissionState())
        try await next.restoreHealthEnvelopes(first.currentHealthEnvelopes, now: time.date)
        XCTAssertTrue(nextStore.restoredFromCache)
        XCTAssertEqual(nextStore.snapshot.seats.map(\.seatID), ["CODEX"])
        XCTAssertEqual(nextStore.snapshot, firstStore.snapshot)
        let duplicate = try await next.pollEnvelopes(now: time.date)
        XCTAssertEqual(duplicate.readingsAccepted, 0)
        XCTAssertEqual(duplicate.rejectedCount, 2)
    }

    func testReadOnlyMacHealthSourcesAreBoundToMacPublisher() async throws {
        let initial = try list(executor: nil)
        let time = try XCTUnwrap(ReportTimestamp(text: timeText))
        let reports = [
            ("mac-agents", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","agents":[]}"#),
            ("worker-health", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","workers":[]}"#),
            ("doctor-report", #"{"generatedAt":"\#(timeText)","tools":[]}"#)
        ]
        var rows = [[String: Any]]()
        for (source, payload) in reports {
            for host in [ReadingHost.mac, .server] {
                let envelope = try ReadingEnvelope.seal(
                    host: host, source: source, schema: 1, collectedAt: time, publishedAt: time,
                    trustListVersion: 1, recipients: [(keys.deviceId, keys.readingPublicKey)],
                    plaintext: Array(payload.utf8), signingKey: host == .mac ? macPublisher : publisher
                )
                rows.append(["id": rows.count + 1, "created_at": timeText,
                             "blob": try Data(envelope.encodedBytes()).base64EncodedString()])
            }
        }
        let batch = try JSONSerialization.data(withJSONObject: ["envelopes": rows, "cursor": rows.count])
        let (store, sync) = try await session(initial, executor: nil, responses: [
            "/v1/envelopes/\(try keys.deviceId)": batch
        ], healthAndSeatsOnly: true)
        let summary = try await sync.pollEnvelopes(now: time.date)
        XCTAssertEqual(summary.readingsAccepted, 3)
        XCTAssertEqual(summary.rejectedCount, 3)
        XCTAssertEqual(Set(sync.currentHealthEnvelopes.keys), Set(reports.map { "mac|" + $0.0 }))
        XCTAssertEqual(store.snapshot.connection, .reported)
    }
}
