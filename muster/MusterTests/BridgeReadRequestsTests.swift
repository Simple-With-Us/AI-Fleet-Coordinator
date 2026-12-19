import XCTest
import MusterRemote
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// The design's read budgets (Mac Read Budgets). A refused ask changes nothing.
final class BridgeReadRequestsTests: XCTestCase {
    private let device = "d-" + String(repeating: "ab", count: 12)
    private let other = "d-" + String(repeating: "cd", count: 12)
    private let now = Date(timeIntervalSince1970: 1_795_000_000)

    /// Asks at `date` and decides it at `date`, so the ask is inside its two-minute life.
    private func handle(
        _ requests: inout BridgeReadRequests, _ verb: String, nonce: String, at date: Date,
        enabled: Bool = true, devices: Set<String>? = nil, lifetime: TimeInterval = 120
    ) -> BridgeReadOutcome {
        let ask = BridgeReadAsk(
            verb: verb, deviceId: device, nonce: nonce, issuedAt: date,
            expiresAt: date.addingTimeInterval(lifetime))
        return requests.handle(ask, now: date, isEnabled: enabled, knownDeviceIds: devices ?? [device])
    }

    func testAnAskIsRefusedWhileTheBridgeIsOff() {
        var requests = BridgeReadRequests()
        let before = requests.state
        XCTAssertEqual(
            handle(&requests, "refresh-cheap", nonce: "a", at: now, enabled: false),
            .refused(.bridgeOff))
        XCTAssertEqual(requests.state, before)
    }

    func testADeviceThatIsNotOnTheTrustListIsRefused() {
        var requests = BridgeReadRequests()
        let before = requests.state
        XCTAssertEqual(
            handle(&requests, "refresh-cheap", nonce: "a", at: now, devices: [other]),
            .refused(.unknownDevice))
        XCTAssertEqual(requests.state, before)
    }

    func testAnExpiredAskIsRefused() {
        var requests = BridgeReadRequests()
        let before = requests.state
        // Issued 200 seconds ago with the design's two-minute life, and decided now.
        let ask = BridgeReadAsk(
            verb: "refresh-cheap", deviceId: device, nonce: "a",
            issuedAt: now.addingTimeInterval(-200), expiresAt: now.addingTimeInterval(-80))
        XCTAssertEqual(
            requests.handle(ask, now: now, isEnabled: true, knownDeviceIds: [device]),
            .refused(.expired))
        XCTAssertEqual(requests.state, before)
    }

    func testAnUnknownVerbIsRefused() {
        var requests = BridgeReadRequests()
        let before = requests.state
        XCTAssertEqual(
            handle(&requests, "refresh-bogus", nonce: "a", at: now), .refused(.unknownVerb))
        XCTAssertEqual(requests.state, before)
    }

    func testMilestone3VerbsAndFleetViewBudget() {
        var requests = BridgeReadRequests()
        XCTAssertEqual(
            handle(&requests, "refresh-controls", nonce: "c1", at: now), .accepted(.refreshControls))
        XCTAssertEqual(
            handle(&requests, "refresh-recall", nonce: "r1", at: now), .accepted(.refreshRecall))
        XCTAssertEqual(
            handle(&requests, "refresh-fleet-view", nonce: "f1", at: now), .accepted(.refreshFleetView))
        let before = requests.state
        XCTAssertEqual(
            handle(&requests, "refresh-fleet-view", nonce: "f2", at: now.addingTimeInterval(599)),
            .refused(.fleetViewTooSoon))
        XCTAssertEqual(requests.state, before, "a refused ask changes nothing")
        XCTAssertEqual(
            handle(&requests, "refresh-fleet-view", nonce: "f3", at: now.addingTimeInterval(600)),
            .accepted(.refreshFleetView))
    }

    func testHandleSealedEnvelopeVerifiesKeyReplayAndBridgeSwitch() throws {
        let ownerKey = P256SigningKey()
        let macAgreement = P256Agreement()
        let macAgreementSPKI = try P256PublicKeySPKI(x963: Array(macAgreement.publicKey.x963Representation))
        let requestKey = P256SigningKey()
        let approvalKey = P256SigningKey()
        let dummyAgr = try P256PublicKeySPKI(x963: Array(P256Agreement().publicKey.x963Representation))
        let trustDevice = try TrustListDevice(
            deviceId: device, name: "Fixture Phone",
            approvalKey: try approvalKey.publicKey,
            requestKey: try requestKey.publicKey,
            readingKey: dummyAgr,
            notificationKey: dummyAgr)
        var services: [TrustListServices.ServiceName: P256PublicKeySPKI?] = [:]
        for name in TrustListServices.ServiceName.allCases { services[name] = .some(nil) }
        services[.macAgreement] = macAgreementSPKI
        let issuedText = SpecTime.format(Int64(now.timeIntervalSince1970))
        let expiresText = SpecTime.format(Int64(now.timeIntervalSince1970) + 120)
        let body = try TrustListBody(
            version: 1, previousSHA256: nil,
            issuedAt: try XCTUnwrap(SpecTime(text: issuedText)),
            ownerKey: try ownerKey.publicKey,
            closed: false, devices: [trustDevice],
            services: try TrustListServices(keys: services), reopenTag: nil)
        let trustList = try SignedTrustList(
            body: body,
            ownerSignature: try ownerKey.sign(Array("fixture".utf8)),
            countersignatures: [])

        let payload = try ReadRequestPayload(
            verb: .refreshControls,
            deviceId: device,
            nonce: String(repeating: "1", count: 32),
            issuedAt: try XCTUnwrap(ReportTimestamp(text: issuedText)),
            expiresAt: try XCTUnwrap(ReportTimestamp(text: expiresText)),
            trustListVersion: 1)
        let sealed = try ReadRequestEnvelope.seal(
            payload: payload,
            deviceRequestSigningKey: requestKey,
            macAgreementPublicKey: macAgreementSPKI)
        let sealedWrongKey = try ReadRequestEnvelope.seal(
            payload: payload,
            deviceRequestSigningKey: approvalKey,
            macAgreementPublicKey: macAgreementSPKI)

        var requests = BridgeReadRequests()
        XCTAssertEqual(
            requests.handleSealedEnvelope(
                sealed, macAgreementPrivateKey: macAgreement, trustList: trustList, now: now, isEnabled: false),
            .refused(.bridgeOff))
        XCTAssertTrue(requests.state.seenNonces.isEmpty)

        XCTAssertEqual(
            requests.handleSealedEnvelope(
                sealedWrongKey, macAgreementPrivateKey: macAgreement, trustList: trustList, now: now, isEnabled: true),
            .refused(.invalidEnvelope))
        XCTAssertTrue(requests.state.seenNonces.isEmpty)

        XCTAssertEqual(
            requests.handleSealedEnvelope(
                sealed, macAgreementPrivateKey: macAgreement, trustList: trustList, now: now, isEnabled: true),
            .accepted(.refreshControls))
        XCTAssertEqual(
            requests.handleSealedEnvelope(
                sealed, macAgreementPrivateKey: macAgreement, trustList: trustList, now: now, isEnabled: true),
            .refused(.replayed))
        XCTAssertEqual(
            requests.handleSealedEnvelope(
                sealed,
                macAgreementPrivateKey: macAgreement,
                trustList: trustList,
                now: now.addingTimeInterval(121),
                isEnabled: true),
            .refused(.expired))
    }

    func testAReplayedNonceIsRefused() {
        var requests = BridgeReadRequests()
        XCTAssertEqual(
            handle(&requests, "refresh-cheap", nonce: "a", at: now), .accepted(.refreshCheap))
        let before = requests.state
        XCTAssertEqual(
            handle(&requests, "refresh-cheap", nonce: "a", at: now.addingTimeInterval(700)),
            .refused(.replayed))
        XCTAssertEqual(requests.state, before)
    }

    /// `refresh-cheap`: at most once per ten minutes, counted from the last attempt.
    func testRefreshCheapWaitsTenMinutesFromTheLastAttempt() {
        var requests = BridgeReadRequests()
        XCTAssertEqual(
            handle(&requests, "refresh-cheap", nonce: "a", at: now), .accepted(.refreshCheap))
        let before = requests.state
        XCTAssertEqual(
            handle(&requests, "refresh-cheap", nonce: "b", at: now.addingTimeInterval(599)),
            .refused(.cheapTooSoon))
        XCTAssertEqual(requests.state, before, "a refused ask changes nothing")
        XCTAssertEqual(
            handle(&requests, "refresh-cheap", nonce: "c", at: now.addingTimeInterval(600)),
            .accepted(.refreshCheap))
        XCTAssertEqual(requests.state.lastCheapAttemptAt, now.addingTimeInterval(600))
    }

    /// `refresh-seats`: at most one read per fifteen minutes, and four reads for one ask.
    func testRefreshSeatsGrantsFourReadsAndWaitsFifteenMinutes() {
        var requests = BridgeReadRequests()
        XCTAssertEqual(
            handle(&requests, "refresh-seats", nonce: "s1", at: now), .accepted(.refreshSeats))
        XCTAssertEqual(requests.state.seatsReadsLeft, 4)
        XCTAssertTrue(requests.consumeSeatsRead())
        XCTAssertTrue(requests.consumeSeatsRead())
        XCTAssertTrue(requests.consumeSeatsRead())
        XCTAssertTrue(requests.consumeSeatsRead())
        XCTAssertFalse(requests.consumeSeatsRead(), "one ask pays for four seat reads")
        let before = requests.state
        XCTAssertEqual(
            handle(&requests, "refresh-seats", nonce: "s2", at: now.addingTimeInterval(899)),
            .refused(.seatsTooSoon))
        XCTAssertEqual(requests.state, before)
        XCTAssertEqual(
            handle(&requests, "refresh-seats", nonce: "s3", at: now.addingTimeInterval(900)),
            .accepted(.refreshSeats))
        XCTAssertEqual(requests.state.seatsReadsLeft, 4)
    }

    func testNoSeatReadIsGrantedWithoutAnAcceptedSeatsAsk() {
        var requests = BridgeReadRequests()
        XCTAssertFalse(requests.consumeSeatsRead())
    }

    func testTheBudgetsSurviveTheSettingsRoundTrip() {
        var requests = BridgeReadRequests()
        XCTAssertEqual(
            handle(&requests, "refresh-seats", nonce: "s1", at: now), .accepted(.refreshSeats))
        XCTAssertTrue(requests.consumeSeatsRead())
        let settings = requests.applied(to: BridgeSettings())
        var restored = BridgeReadRequests(settings: settings)
        XCTAssertEqual(restored.state.seatsReadsLeft, 3)
        XCTAssertEqual(restored.state.lastSeatsAttemptAt, now)
        XCTAssertEqual(
            handle(&restored, "refresh-seats", nonce: "s2", at: now.addingTimeInterval(60)),
            .refused(.seatsTooSoon))
    }
}
