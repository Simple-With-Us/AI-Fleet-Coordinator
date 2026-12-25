import Foundation
import MusterKit
import MusterRemote
import XCTest

final class CompanionPairingTests: XCTestCase {
    private func candidate(_ device: TrustListDevice, id: String? = nil, name: String? = nil,
                           reading: String? = nil) -> CompanionCandidate {
        CompanionCandidate(deviceId: id ?? device.deviceId, name: name ?? device.name,
                           approvalKey: device.approvalKey.base64url, requestKey: device.requestKey.base64url,
                           readingKey: reading ?? device.readingKey.base64url,
                           notificationKey: device.notificationKey.base64url)
    }

    func testOwnerSignsOnlyOneReaderAndTwoPublishers() throws {
        let device = try DeviceKeyBundle.generate().makeTrustListDevice(name: "My iPad")
        let owner = P256SigningKey(), mac = P256SigningKey(), server = P256SigningKey()
        let body = try CompanionOwner.initialBody(device: candidate(device), owner: owner.publicKey,
            mac: mac.publicKey, server: server.publicKey, now: Date(timeIntervalSince1970: 1_800_000_000))
        XCTAssertEqual(body.version, 1)
        XCTAssertNil(body.previousSHA256)
        XCTAssertEqual(body.devices, [device])
        XCTAssertEqual(body.services.keys.values.compactMap { $0 }.count, 2)
        XCTAssertEqual(body.services.key(.macPublisher), try mac.publicKey)
        XCTAssertEqual(body.services.key(.serverPublisher), try server.publicKey)
        let entry = try SignedTrustList(body: body, ownerSignature: owner.sign(body.ownerSigningBytes()),
                                       countersignatures: [])
        let history = try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: owner.publicKey, toSHA256: nil, toVersion: nil)
        ])
        let context = try OwnerTrustContext(pin: OwnerPin(ownerKey: owner.publicKey), history: history)
        let parsed = try SignedTrustList.parse(entry.canonicalEntryBytes())
        XCTAssertEqual(TrustChainVerifier(context: context).verifyChain([parsed], held: nil), .accepted)
    }

    func testCandidateBindsAllKeysAndRejectsMismatchedIdentity() throws {
        let device = try DeviceKeyBundle.generate().makeTrustListDevice(name: "My iPhone")
        let second = try DeviceKeyBundle.generate().makeTrustListDevice(name: "Other iPhone")
        XCTAssertEqual(try candidate(device).validated(), device)
        XCTAssertThrowsError(try candidate(device, id: second.deviceId).validated())
        XCTAssertThrowsError(try candidate(device, name: "Phone\u{202e}name").validated())
        XCTAssertThrowsError(try candidate(device, reading: device.approvalKey.base64url).validated())
        XCTAssertNotEqual(candidate(device).fingerprint,
                          candidate(device, reading: second.readingKey.base64url).fingerprint)
    }

    func testRejectsCommandsAndUntrustedDestinationsBeforeNetworking() async throws {
        let origin = try XCTUnwrap(URL(string: "https://hub.invalid"))
        let relay = CompanionRelay(origin: origin, token: "fixture", serverPublisher: "fixture")
        for raw in ["https://other.invalid/v1/envelopes", "http://hub.invalid/v1/envelopes",
                    "https://hub.invalid:8443/v1/envelopes", "https://hub.invalid/v1/jobs",
                    "https://hub.invalid/v1/envelopes?target=other", "https://hub.invalid/v1/pairings/bad/reviewed",
                    "https://hub.invalid/v1/envelopes", "https://hub.invalid/v1/envelopes?to=bad",
                    "https://hub.invalid/v1/envelopes?to=d-000000000000000000000000&extra=1",
                    "https://hub.invalid/v1/trust-chains?to=d-000000000000000000000000"] {
            do {
                _ = try await relay.send(.init(method: "POST", url: XCTUnwrap(URL(string: raw)),
                                               headers: [:], body: nil))
                XCTFail("Unexpected access to \(raw)")
            } catch PairingFailure.configuration { continue }
        }
    }

    func testDedicatedPairingScope() throws {
        XCTAssertEqual(try FleetSecrets.declaredAccount(project: "ai-fleet-coordinator", folder: "/muster-pairing"),
                       "muster-afc-pairing-ro")
        XCTAssertThrowsError(try FleetSecrets().companionValue("MUSTER_HUB_ADMIN_TOKEN"))
    }

    @MainActor
    func testRefreshRecoversTheSavedFirstGrantAndPublishReachesThatReader() async throws {
        let reader = DeviceKeyBundle.generate()
        let device = try reader.makeTrustListDevice(name: "Fixture iPad")
        let candidate = self.candidate(device)
        let origin = try XCTUnwrap(URL(string: "https://hub.invalid"))
        let wire = RecoveryHub(candidate: candidate)
        let identifier = "muster-pairing-test-" + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: identifier))
        let grant = FileManager.default.temporaryDirectory.appendingPathComponent(identifier)
        defer {
            try? FileManager.default.removeItem(at: grant)
            defaults.removePersistentDomain(forName: identifier)
        }
        let owner = try FixtureOwner(grant: grant, serverPublisher: P256SigningKey().publicKey.base64url)
        let hub = CompanionRelay(origin: origin, token: "fixture", serverPublisher: owner.serverPublisher,
                                 transport: wire)
        let model = CompanionPairingModel(defaults: defaults, loadSession: { _ in (hub, owner) }, readReports: {
            let stamp = SpecTime.format(Int64(Date().timeIntervalSince1970))
            var report = MacReportContents()
            report.workerHealth = Data("""
                {"schemaVersion":1,"tool":"fleet-worker-health","generatedAt":"\(stamp)","reachable":true,
                 "worst":"ok","seats":[{"seat":"CODEX","state":"ok","minted":true}]}
                """.utf8)
            return report
        })

        await model.setEnabled(true)
        await model.reload()
        XCTAssertEqual(model.pending, [candidate])
        await model.approve(candidate)
        let saved = try Data(contentsOf: grant)
        let approved = try owner.verifiedEntry()
        let expected = try Data(ChainRequestDocument(chain: [approved]).encodedBytes())
        XCTAssertEqual(approved.body.devices, [device])
        XCTAssertEqual(model.paired.map(\.id), [device.deviceId])
        XCTAssertFalse(model.hubConfirmed)
        XCTAssertNil(model.lastPublished)
        let failedAttempts = await wire.uploadAttempts
        XCTAssertEqual(failedAttempts, [expected])

        await model.reload()
        XCTAssertTrue(model.hubConfirmed)
        await model.publish()
        XCTAssertNotNil(model.lastPublished)
        XCTAssertEqual(try Data(contentsOf: grant), saved)
        let attempts = await wire.uploadAttempts
        let reviewed = await wire.reviewed
        let deliveries = await wire.envelopes
        XCTAssertEqual(attempts, [expected, expected])
        XCTAssertEqual(reviewed, [device.deviceId])
        XCTAssertEqual(deliveries.count, 1)

        let hubChain = await wire.current
        let receivedChain = try ChainRequestDocument.parse(Array(XCTUnwrap(hubChain)))
        XCTAssertEqual(receivedChain.chain, [approved])
        var admission = try ReadingAdmissionGuard(deviceId: device.deviceId, appliedTrustList: approved)
        let bytes = try XCTUnwrap(deliveries.first)
        let opened = try admission.admit(envelopeBytes: Array(bytes), readingPrivateKey: reader.readingKey, now: Date())
        XCTAssertEqual(opened.source, "worker-health")
        var readings = PublishedReadings()
        try readings.ingest(.init(host: opened.host.rawValue, source: opened.source, schema: Int(opened.schema),
                                  collectedAt: opened.collectedAt.date, publishedAt: opened.publishedAt.date),
                            payload: Data(opened.plaintext), now: Date())

        await wire.replaceLatestWithConflict()
        await model.reload()
        await model.publish()
        XCTAssertFalse(model.hubConfirmed)
        let afterConflict = await wire.envelopes
        let uploadsAfterConflict = await wire.uploadAttempts
        XCTAssertEqual(afterConflict, deliveries)
        XCTAssertEqual(uploadsAfterConflict, attempts)
        await model.setEnabled(false)
        XCTAssertFalse(model.enabled)
        XCTAssertEqual(model.paired.map(\.id), [device.deviceId])
        XCTAssertEqual(try Data(contentsOf: grant), saved)
    }
}

private struct FixtureOwner: CompanionEnrollment {
    let grant: URL
    let serverPublisher: String
    let signing = P256SigningKey()
    let publisher = P256SigningKey()
    var ownerKey: P256PublicKeySPKI { get throws { try signing.publicKey } }
    var firstEntry: Data? { try? Data(contentsOf: grant) }

    func approving(_ device: CompanionCandidate) throws -> Self {
        let body = try CompanionOwner.initialBody(device: device, owner: ownerKey, mac: publisher.publicKey,
            server: P256PublicKeySPKI(base64url: serverPublisher), now: Date())
        let list = try SignedTrustList(body: body, ownerSignature: signing.sign(body.ownerSigningBytes()),
                                       countersignatures: [])
        try Data(list.canonicalEntryBytes()).write(to: grant, options: .withoutOverwriting)
        return self
    }
}

private actor RecoveryHub: HubHTTPTransport {
    let candidate: CompanionCandidate
    private(set) var uploadAttempts: [Data] = []
    private(set) var reviewed: [String] = []
    private(set) var envelopes: [Data] = []
    private(set) var current: Data?

    init(candidate: CompanionCandidate) { self.candidate = candidate }
    func replaceLatestWithConflict() { current = Data("different hub list".utf8) }

    func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
        func reply(_ object: [String: Any], status: Int = 200) throws -> HubHTTPResponse {
            try HubHTTPResponse(statusCode: status, body: JSONSerialization.data(withJSONObject: object))
        }
        switch (request.method, request.url.path) {
        case ("GET", "/v1/pairings/pending"):
            let device = ["deviceId": candidate.id, "name": candidate.name, "approvalKey": candidate.approvalKey,
                          "requestKey": candidate.requestKey, "readingKey": candidate.readingKey,
                          "notificationKey": candidate.notificationKey]
            return try reply(["devices": [device]])
        case ("GET", "/v1/trust-chains/latest"):
            guard let current else { return try reply(["error": "no_trust_chain"], status: 404) }
            return try reply(["id": 1, "created_at": "2026-12-01T00:00:00Z", "blob": current.base64EncodedString()])
        case ("POST", "/v1/trust-chains"):
            let blob = try XCTUnwrap(Data(base64Encoded: XCTUnwrap(request.body)))
            uploadAttempts.append(blob)
            if uploadAttempts.count == 1 { throw URLError(.notConnectedToInternet) }
            current = blob
            return try reply(["ok": true, "id": 1])
        case ("POST", "/v1/pairings/\(candidate.id)/reviewed"):
            reviewed.append(candidate.id)
            return try reply(["ok": true, "deviceId": candidate.id])
        case ("POST", "/v1/envelopes"):
            XCTAssertEqual(request.url.query, "to=" + candidate.id)
            XCTAssertEqual(reviewed, [candidate.id])
            envelopes.append(try XCTUnwrap(Data(base64Encoded: XCTUnwrap(request.body))))
            return try reply(["ok": true, "id": 1, "device_id": candidate.id])
        default:
            XCTFail("Unexpected request to the offline fixture")
            throw PairingFailure.unexpected
        }
    }
}
