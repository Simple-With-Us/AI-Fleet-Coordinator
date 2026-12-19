import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
import MusterKit
import XCTest
@testable import MusterRemote

final class ReadingEnvelopeTests: XCTestCase {

    // Generated directly by `scripts/muster_agent/muster_pub.py` using the spec's
    // deterministic test keys (`server publisher`, `device A reading`, `device B reading`,
    // `device A approval`, `device B approval`, and `reading vector ephemeral 1`).
    private static let pythonServerStatusEnvelopeJSON = """
    {"ciphertext":[{"ct":"v2e5xDvNpy2ubtGDFt2uy-8kkFHQfZ3sLGPdQqY6BwVSDXZvz8zU1smIEbPrXWlWco4Vqyim1cAYi25Vn19v_zrahRddU2lPAa7o12KbUvJQnAP7LN690SrRperew6Di4NABfGAkWVuZe8L8Dk9RGmjI69UGp25efPJa65mvsvbRmyMwjZQL__ESYpJ5IDtJyo3G8nBrRboxgVmrc46bogEDpQu17_wsvlCYfjIwBh1cMZ3ZeQlybDtqZzUNHh-Fwy83WJC9dvHyLCL7DGsrzAQG","enc":"BDOHEdCyOW3pQq6h2lC2kN_3F_A8yBPWV_i0Ib0noCRgtjZAp6a3yClWmmr9l4R1aTB27_xXDeSgV0eaOCPyJH0"},{"ct":"M03juZPqJUHT0EGsgOjiA-0n_oshLHBnzYfX0xba_vvbZkjbJZDRCddCOGmEX2HKUiumptZDnjjnR594qIy1mGuS7rjrG2m2VmgCUvspL36vytEUpk2Yc35Fw3ZyMuvaIdJPA0fo9LXTBOHcn5ApV_J2t9QhMUkbtzVfGPBDLI7bZMys8NNgIC83qoZGYhnJEqIcLbOchavvLTNw-wV3q191JbXU__gKo0Q9-UDmiequlhMnEczCZSp6qJhaFd9DP46jxma49qaiAQudBS56zpHs","enc":"BDOHEdCyOW3pQq6h2lC2kN_3F_A8yBPWV_i0Ib0noCRgtjZAp6a3yClWmmr9l4R1aTB27_xXDeSgV0eaOCPyJH0"}],"collectedAt":"2026-12-18T12:34:56.654321Z","contract":"muster-reading/1","host":"server","keyId":"b00e43018451866b","publishedAt":"2026-12-18T12:34:57Z","recipients":["d-ae9428d695e414bcefc0ef5b","d-629e62343180ad883d8f7a47"],"schema":1,"signature":"MEQCIALVu1fjP8QVDTW65xn9dF7C8BVu92mkowmLQL9bB4MGAiAj90qGeXcr1j2l-YUQPHuTHiwBxoeNpfzOmHOdAT5edA","source":"server-status","trustListVersion":1}
    """

    private static let pythonHeartbeatJSON = """
    {"body":{"at":"2026-12-18T12:35:00Z","closed":false,"contract":"muster-signed-ack/1","finalRefusals":[],"helperTrustListVersion":1,"signedByCurrentKey":true,"trustListSHA256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},"keyId":"b00e43018451866b","kind":"ack","protocol":"muster-pub/1","signature":"MEQCIFRq9AitUaBCvP2xc0ooHc6-aCw3oaszTnyjCA7Sov1WAiBy075eYK1ZZp990qhLbsuulHQl4t-oEoLfcQh5jzmwnA"}
    """

    private func agreementKey(label: String) throws -> P256.KeyAgreement.PrivateKey {
        try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(TestKeys.scalar(fromLabel: label)))
    }

    private func deviceId(label: String) throws -> String {
        let key = try TestKeys.signingKey(label: label).publicKey
        return "d-" + String(key.fingerprintHex.prefix(24))
    }

    private func makeTrustList(
        version: Int64 = 1,
        closed: Bool = false,
        includeDeviceA: Bool = true,
        includeDeviceB: Bool = true,
        serverPublisher: P256PublicKeySPKI? = nil,
        macPublisher: P256PublicKeySPKI? = nil
    ) throws -> SignedTrustList {
        let owner = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let serverPub = try serverPublisher ?? TestKeys.signingKey(label: "server publisher").publicKey
        var devices = [TrustListDevice]()
        if !closed {
            if includeDeviceA {
                devices.append(try TrustListDevice(
                    deviceId: try deviceId(label: "device A approval"),
                    name: "iPhone A",
                    approvalKey: try TestKeys.signingKey(label: "device A approval").publicKey,
                    requestKey: try TestKeys.signingKey(label: "device A request").publicKey,
                    readingKey: try P256PublicKeySPKI(x963: Array(try agreementKey(label: "device A reading").publicKey.x963Representation)),
                    notificationKey: try P256PublicKeySPKI(x963: Array(try agreementKey(label: "device A notification").publicKey.x963Representation))
                ))
            }
            if includeDeviceB {
                devices.append(try TrustListDevice(
                    deviceId: try deviceId(label: "device B approval"),
                    name: "iPad B",
                    approvalKey: try TestKeys.signingKey(label: "device B approval").publicKey,
                    requestKey: try TestKeys.signingKey(label: "device B request").publicKey,
                    readingKey: try P256PublicKeySPKI(x963: Array(try agreementKey(label: "device B reading").publicKey.x963Representation)),
                    notificationKey: try P256PublicKeySPKI(x963: Array(try agreementKey(label: "device B notification").publicKey.x963Representation))
                ))
            }
        }
        let services = try TrustListServices(keys: [
            .macPublisher: macPublisher,
            .macExecutor: nil,
            .macAgreement: nil,
            .serverPublisher: serverPub,
            .serverExecutor: nil,
            .serverExecutorAgreement: nil,
            .serverHelper: nil,
        ])
        let body = try TrustListBody(
            version: version,
            previousSHA256: version == 1 ? nil : String(repeating: "a", count: 64),
            issuedAt: SpecTime(text: "2026-12-18T12:00:00Z")!,
            ownerKey: try owner.publicKey,
            closed: closed,
            devices: devices,
            services: services,
            reopenTag: nil
        )
        let sig = try owner.sign(MusterMessagePrefix.trustList + (try body.toCanonicalValue().canonicalBytes()))
        return try SignedTrustList(body: body, ownerSignature: sig, countersignatures: [])
    }

    // MARK: - Cross-language Python -> Swift -> MusterKit

    func testOpensPythonPublisherEnvelopeAndIngestsIntoMusterKit() throws {
        let trustList = try makeTrustList()
        let deviceA = try deviceId(label: "device A approval")
        let deviceB = try deviceId(label: "device B approval")
        let readKeyA = try agreementKey(label: "device A reading")
        let readKeyB = try agreementKey(label: "device B reading")
        let now = ReportTimestamp(text: "2026-12-18T12:35:00Z")!.date

        var guardA = try ReadingAdmissionGuard(deviceId: deviceA, appliedTrustList: trustList)
        let openedA = try guardA.admit(
            envelopeBytes: Array(Self.pythonServerStatusEnvelopeJSON.utf8),
            readingPrivateKey: readKeyA,
            now: now
        )
        XCTAssertEqual(openedA.host, .server)
        XCTAssertEqual(openedA.source, "server-status")
        XCTAssertEqual(openedA.schema, 1)
        XCTAssertEqual(openedA.collectedAt.text, "2026-12-18T12:34:56.654321Z")
        XCTAssertEqual(openedA.publishedAt.text, "2026-12-18T12:34:57Z")

        // Device B opens the exact same multi-recipient envelope independently.
        var guardB = try ReadingAdmissionGuard(deviceId: deviceB, appliedTrustList: trustList)
        let openedB = try guardB.admit(
            envelopeBytes: Array(Self.pythonServerStatusEnvelopeJSON.utf8),
            readingPrivateKey: readKeyB,
            now: now
        )
        XCTAssertEqual(openedA.plaintext, openedB.plaintext)

        // Feed directly into MusterKit.PublishedReadings using the exact verified wire strings.
        let metadata = try PublishedReadingMetadata(
            host: openedA.host.rawValue,
            source: openedA.source,
            schema: Int(openedA.schema),
            collectedAt: openedA.collectedAt.text,
            publishedAt: openedA.publishedAt.text
        )
        var readings = PublishedReadings()
        try readings.ingest(metadata, payload: Data(openedA.plaintext), now: now)
        let snapshot = readings.snapshot(at: now)
        XCTAssertEqual(snapshot.connection, .reported)
        XCTAssertEqual(snapshot.server.state, .healthy)
        XCTAssertEqual(snapshot.units.map(\.title), ["fleet-status.timer"])
        XCTAssertTrue(snapshot.allOffers.isEmpty)
    }

    func testTamperedOtherRecipientCiphertextRejectedBeforeDecryption() throws {
        let trustList = try makeTrustList()
        let deviceA = try deviceId(label: "device A approval")
        let readKeyA = try agreementKey(label: "device A reading")
        let now = ReportTimestamp(text: "2026-12-18T12:35:00Z")!.date

        // Mutate recipient B's ciphertext while leaving recipient A's untouched.
        let tampered = Self.pythonServerStatusEnvelopeJSON.replacingOccurrences(
            of: "M03juZPqJUHT0EGsgOjiA",
            with: "N03juZPqJUHT0EGsgOjiA"
        )
        var guardA = try ReadingAdmissionGuard(deviceId: deviceA, appliedTrustList: trustList)
        XCTAssertThrowsError(
            try guardA.admit(envelopeBytes: Array(tampered.utf8), readingPrivateKey: readKeyA, now: now)
        ) { error in
            XCTAssertEqual(error as? ReadingAdmissionError, .envelopeInvalid(.signatureInvalid))
        }
        // Failed admission must not pollute watermarks or seen digests.
        let state = guardA.exportState()
        XCTAssertTrue(state.highWaterMicroseconds.isEmpty)
        XCTAssertTrue(state.seenEnvelopeDigests.isEmpty)
    }

    func testPythonHeartbeatVerifiesAndAssessesConsistency() throws {
        let heartbeat = try PublisherHeartbeat.parse(Array(Self.pythonHeartbeatJSON.utf8))
        let serverPub = try TestKeys.signingKey(label: "server publisher").publicKey
        let roguePub = try TestKeys.signingKey(label: TestKeys.Labels.rogueHelper).publicKey

        XCTAssertTrue(heartbeat.verify(with: serverPub))
        XCTAssertFalse(heartbeat.verify(with: roguePub))

        let heldV1 = try makeTrustList(version: 1)
        // Python heartbeat carries hash "bbb...", which differs from heldV1.entryHashHex.
        let assessment = try heartbeat.verifyAndAssess(against: heldV1)
        XCTAssertEqual(
            assessment,
            .contradictsHeld(
                serverVersion: 1,
                serverHash: String(repeating: "b", count: 64),
                heldHash: heldV1.entryHashHex
            )
        )

        // Null version must be checked first (spec sections 10 and 13).
        let emptyAck = try SignedAckBody(
            helperTrustListVersion: nil,
            closed: false,
            signedByCurrentKey: false,
            trustListSHA256: nil,
            at: SpecTime(text: "2026-12-18T12:35:00Z")!
        )
        let signer = try TestKeys.signingKey(label: "server publisher")
        let emptySig = try signer.sign(MusterMessagePrefix.signedAck + (try emptyAck.toCanonicalValue().canonicalBytes()))
        let emptyHeartbeat = try PublisherHeartbeat(body: emptyAck, keyId: serverPub.keyIdHex, signature: emptySig)
        XCTAssertEqual(try emptyHeartbeat.verifyAndAssess(against: heldV1), .serverHoldsNoList)

        let matchingAck = try SignedAckBody(
            helperTrustListVersion: 1,
            closed: false,
            signedByCurrentKey: true,
            trustListSHA256: heldV1.entryHashHex,
            at: SpecTime(text: "2026-12-18T12:35:00Z")!
        )
        let matchingSig = try signer.sign(MusterMessagePrefix.signedAck + (try matchingAck.toCanonicalValue().canonicalBytes()))
        let matchingHeartbeat = try PublisherHeartbeat(body: matchingAck, keyId: serverPub.keyIdHex, signature: matchingSig)
        XCTAssertEqual(try matchingHeartbeat.verifyAndAssess(against: heldV1), .matchesHeld)

        let heldV2 = try makeTrustList(version: 2)
        XCTAssertEqual(
            try matchingHeartbeat.verifyAndAssess(against: heldV2),
            .serverBehind(serverVersion: 1, heldVersion: 2)
        )
    }

    // MARK: - Replay protection, host pinning, partitions, and persistence

    func testReplayFutureSkewCrossHostAndPartitionedWatermarks() throws {
        let serverPubKey = try TestKeys.signingKey(label: "server publisher")
        let macPubKey = try TestKeys.signingKey(label: "mac publisher")
        let trustList = try makeTrustList(
            version: 2,
            serverPublisher: try serverPubKey.publicKey,
            macPublisher: try macPubKey.publicKey
        )
        let deviceA = try deviceId(label: "device A approval")
        let readKeyA = try agreementKey(label: "device A reading")
        let readPubA = try P256PublicKeySPKI(x963: Array(readKeyA.publicKey.x963Representation))
        let now = ReportTimestamp(text: "2026-12-18T12:40:00Z")!.date

        var guardA = try ReadingAdmissionGuard(deviceId: deviceA, appliedTrustList: trustList)

        // 1. Cross-host signer refusal: macPublisher cannot sign a `server` reading.
        let wrongHostEnv = try ReadingEnvelope.seal(
            host: .server,
            source: "server-status",
            schema: 1,
            collectedAt: ReportTimestamp(text: "2026-12-18T12:39:00Z")!,
            publishedAt: ReportTimestamp(text: "2026-12-18T12:39:01Z")!,
            trustListVersion: 2,
            recipients: [(deviceA, readPubA)],
            plaintext: Array("{}".utf8),
            signingKey: macPubKey
        )
        XCTAssertThrowsError(try guardA.admit(envelope: wrongHostEnv, readingPrivateKey: readKeyA, now: now)) { error in
            XCTAssertEqual(error as? ReadingAdmissionError, .envelopeInvalid(.signatureInvalid))
        }

        // 2. Future publishedAt (> +60s skew) refused without advancing state.
        let futureEnv = try ReadingEnvelope.seal(
            host: .server,
            source: "server-status",
            schema: 1,
            collectedAt: ReportTimestamp(text: "2026-12-18T12:40:00Z")!,
            publishedAt: ReportTimestamp(text: "2026-12-18T12:41:01Z")!,
            trustListVersion: 2,
            recipients: [(deviceA, readPubA)],
            plaintext: Array("{}".utf8),
            signingKey: serverPubKey
        )
        XCTAssertThrowsError(try guardA.admit(envelope: futureEnv, readingPrivateKey: readKeyA, now: now)) { error in
            XCTAssertEqual(error as? ReadingAdmissionError, .publishedInFuture)
        }

        // 3. Valid reading admitted, exact replay refused as duplicate, older reading refused as superseded.
        let env1 = try ReadingEnvelope.seal(
            host: .server,
            source: "server-status",
            schema: 1,
            collectedAt: ReportTimestamp(text: "2026-12-18T12:39:10.500000Z")!,
            publishedAt: ReportTimestamp(text: "2026-12-18T12:39:11Z")!,
            trustListVersion: 2,
            recipients: [(deviceA, readPubA)],
            plaintext: Array(#"{"schemaVersion":1}"#.utf8),
            signingKey: serverPubKey
        )
        _ = try guardA.admit(envelope: env1, readingPrivateKey: readKeyA, now: now)
        XCTAssertThrowsError(try guardA.admit(envelope: env1, readingPrivateKey: readKeyA, now: now)) { error in
            XCTAssertEqual(error as? ReadingAdmissionError, .duplicateEnvelope)
        }

        let olderEnv = try ReadingEnvelope.seal(
            host: .server,
            source: "server-status",
            schema: 1,
            collectedAt: ReportTimestamp(text: "2026-12-18T12:39:10.499999Z")!,
            publishedAt: ReportTimestamp(text: "2026-12-18T12:39:12Z")!,
            trustListVersion: 2,
            recipients: [(deviceA, readPubA)],
            plaintext: Array(#"{"schemaVersion":1}"#.utf8),
            signingKey: serverPubKey
        )
        XCTAssertThrowsError(try guardA.admit(envelope: olderEnv, readingPrivateKey: readKeyA, now: now)) { error in
            XCTAssertEqual(error as? ReadingAdmissionError, .supersededReading)
        }

        // 4. Partitioned server-seat-inventory keeps independent watermarks per platform.
        let invCodex = try ReadingEnvelope.seal(
            host: .server,
            source: "server-seat-inventory",
            schema: 1,
            collectedAt: ReportTimestamp(text: "2026-12-18T12:39:20Z")!,
            publishedAt: ReportTimestamp(text: "2026-12-18T12:39:21Z")!,
            trustListVersion: 2,
            recipients: [(deviceA, readPubA)],
            plaintext: Array(#"{"platform":"codex","seats":[]}"#.utf8),
            signingKey: serverPubKey
        )
        let invClaudeEarlier = try ReadingEnvelope.seal(
            host: .server,
            source: "server-seat-inventory",
            schema: 1,
            collectedAt: ReportTimestamp(text: "2026-12-18T12:38:00Z")!,
            publishedAt: ReportTimestamp(text: "2026-12-18T12:39:22Z")!,
            trustListVersion: 2,
            recipients: [(deviceA, readPubA)],
            plaintext: Array(#"{"platform":"claude","seats":[]}"#.utf8),
            signingKey: serverPubKey
        )
        _ = try guardA.admit(envelope: invCodex, readingPrivateKey: readKeyA, now: now)
        _ = try guardA.admit(envelope: invClaudeEarlier, readingPrivateKey: readKeyA, now: now)

        // 5. Persisted ReadingAdmissionState blocks replays across relaunch.
        let encodedState = try JSONEncoder().encode(guardA.exportState())
        let decodedState = try JSONDecoder().decode(ReadingAdmissionState.self, from: encodedState)
        var relaunchedGuard = try ReadingAdmissionGuard(
            deviceId: deviceA,
            appliedTrustList: trustList,
            state: decodedState
        )
        XCTAssertThrowsError(try relaunchedGuard.admit(envelope: env1, readingPrivateKey: readKeyA, now: now)) { error in
            XCTAssertEqual(error as? ReadingAdmissionError, .duplicateEnvelope)
        }
    }

    func testClosedTrustListAndRevokedDeviceRefuseReadings() throws {
        let serverPubKey = try TestKeys.signingKey(label: "server publisher")
        let deviceA = try deviceId(label: "device A approval")
        let readKeyA = try agreementKey(label: "device A reading")
        let readPubA = try P256PublicKeySPKI(x963: Array(readKeyA.publicKey.x963Representation))
        let now = ReportTimestamp(text: "2026-12-18T12:40:00Z")!.date

        let env = try ReadingEnvelope.seal(
            host: .server,
            source: "server-status",
            schema: 1,
            collectedAt: ReportTimestamp(text: "2026-12-18T12:39:00Z")!,
            publishedAt: ReportTimestamp(text: "2026-12-18T12:39:01Z")!,
            trustListVersion: 1,
            recipients: [(deviceA, readPubA)],
            plaintext: Array("{}".utf8),
            signingKey: serverPubKey
        )

        let closedList = try makeTrustList(version: 2, closed: true)
        var closedGuard = try ReadingAdmissionGuard(deviceId: deviceA, appliedTrustList: closedList)
        XCTAssertThrowsError(try closedGuard.admit(envelope: env, readingPrivateKey: readKeyA, now: now)) { error in
            XCTAssertEqual(error as? ReadingAdmissionError, .trustListClosed)
        }

        let withoutA = try makeTrustList(version: 2, closed: false, includeDeviceA: false, includeDeviceB: true)
        var revokedGuard = try ReadingAdmissionGuard(deviceId: deviceA, appliedTrustList: withoutA)
        XCTAssertThrowsError(try revokedGuard.admit(envelope: env, readingPrivateKey: readKeyA, now: now)) { error in
            XCTAssertEqual(error as? ReadingAdmissionError, .deviceNotAuthorized)
        }
    }

    func testReportTimestampOffsetAndPrecisionComparison() {
        let utc = ReportTimestamp(text: "2026-12-18T18:30:00.500000Z")
        let offsetColon = ReportTimestamp(text: "2026-12-18T12:30:00.5-06:00")
        let offsetCompact = ReportTimestamp(text: "2026-12-18T12:30:00.500000-0600")
        let laterMicro = ReportTimestamp(text: "2026-12-18T18:30:00.500001Z")
        XCTAssertNotNil(utc)
        XCTAssertEqual(utc?.epochMicroseconds, offsetColon?.epochMicroseconds)
        XCTAssertEqual(utc?.epochMicroseconds, offsetCompact?.epochMicroseconds)
        XCTAssertLessThan(utc!, laterMicro!)
        XCTAssertNil(ReportTimestamp(text: "2026-02-30T00:00:00Z"))
        XCTAssertNil(ReportTimestamp(text: "2026-12-18T12:00:00.1234567Z"))
        XCTAssertNil(ReportTimestamp(text: "2026-12-18T12:00:00+25:00"))
    }
}
