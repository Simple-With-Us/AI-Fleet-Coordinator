import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

private final class StubActionTransport: HubHTTPTransport, @unchecked Sendable {
    private let lock = NSLock()
    private var responses: [HubHTTPResponse]
    private(set) var requests: [HubHTTPRequest] = []

    init(responses: [HubHTTPResponse]) {
        self.responses = responses
    }

    func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
        lock.lock()
        defer { lock.unlock() }
        requests.append(request)
        guard !responses.isEmpty else {
            throw HubWireError.transportFailure
        }
        return responses.removeFirst()
    }
}

final class ExecEnvelopeTests: XCTestCase {

    private func agreementKey(label: String) throws -> P256.KeyAgreement.PrivateKey {
        try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(TestKeys.scalar(fromLabel: label)))
    }

    private func deviceAId() throws -> String {
        let approvalPub = try TestKeys.signingKey(label: "device A approval").publicKey
        return "d-\(approvalPub.fingerprintHex.prefix(24))"
    }

    #if !os(iOS)
    func testExecRequestAndAnswerRoundTripWithDeterministicKeys() throws {
        let execPriv = try agreementKey(label: "server executor agreement")
        let execPub = try P256PublicKeySPKI(x963: Array(execPriv.publicKey.x963Representation))
        let devARead = try agreementKey(label: "device A reading")
        let devAReadPub = try P256PublicKeySPKI(x963: Array(devARead.publicKey.x963Representation))
        let ephReq = try agreementKey(label: "exec vector request ephemeral 1")
        let ephAns = try agreementKey(label: "exec vector answer ephemeral 1")
        let devId = try deviceAId()

        let job = try MusterJob(jobId: "job001", jobNonce: String(repeating: "a", count: 32), deviceId: devId)
        let planDoc = PlanRequestDocument(job: job)
        let sealedReq = try ExecRequestEnvelope.seal(
            deviceId: devId,
            executorAgreementPublicKey: execPub,
            command: "server status fixture-service --plan",
            stdinDocument: planDoc.toCanonicalValue(),
            ephemeralPrivateKey: ephReq
        )
        // Must match Python `scripts/muster_agent/tests/test_exec_vectors.py` byte-for-byte.
        XCTAssertEqual(
            Hex.encode(Array(SHA256.hash(data: Data(sealedReq)))),
            "af89c7e1a9197ef84f918615ff61da85f5ce6e67245187e2026a39d6f51dbeb1"
        )
        let opened = try ExecRequestEnvelope.open(
            sealedReq,
            expectedDeviceId: devId,
            executorAgreementPrivateKey: execPriv
        )
        XCTAssertEqual(opened.deviceId, devId)
        XCTAssertEqual(opened.command, "server status fixture-service --plan")
        XCTAssertEqual(opened.stdinDocument, planDoc.toCanonicalValue())

        // Wrong deviceId fails deviceIdMismatch before decryption.
        XCTAssertThrowsError(
            try ExecRequestEnvelope.open(
                sealedReq,
                expectedDeviceId: "d-" + String(repeating: "0", count: 24),
                executorAgreementPrivateKey: execPriv
            )
        ) { error in
            XCTAssertEqual(error as? ExecEnvelopeError, .deviceIdMismatch)
        }

        // Wrong agreement key fails decryption.
        let wrongKey = try agreementKey(label: "rogue helper (not enrolled)")
        XCTAssertThrowsError(
            try ExecRequestEnvelope.open(
                sealedReq,
                expectedDeviceId: devId,
                executorAgreementPrivateKey: wrongKey
            )
        ) { error in
            XCTAssertEqual(error as? ExecEnvelopeError, .decryptionFailed)
        }

        // Oversized raw envelope is refused before JSON parsing.
        let huge = [UInt8](repeating: UInt8(ascii: " "), count: ExecEnvelopeLimits.maxEnvelopeBytes + 1)
        XCTAssertThrowsError(
            try ExecRequestEnvelope.open(huge, expectedDeviceId: devId, executorAgreementPrivateKey: execPriv)
        ) { error in
            XCTAssertEqual(error as? ExecEnvelopeError, .envelopeTooLarge)
        }

        // Answer round-trip.
        let rawAnswer = Array(#"{"contract":"fixture-answer/1","ok":true}"#.utf8)
        let sealedAns = try ExecAnswerEnvelope.seal(
            deviceId: devId,
            deviceReadingPublicKey: devAReadPub,
            answerBytes: rawAnswer,
            ephemeralPrivateKey: ephAns
        )
        // Must match Python `scripts/muster_agent/tests/test_exec_vectors.py` byte-for-byte.
        XCTAssertEqual(
            Hex.encode(Array(SHA256.hash(data: Data(sealedAns)))),
            "b6f219afb93446b72141277e34326e2006e5e504d08f6bdab10499e02e2d9df9"
        )
        let openedAns = try ExecAnswerEnvelope.open(
            sealedAns,
            expectedDeviceId: devId,
            deviceReadingPrivateKey: devARead
        )
        XCTAssertEqual(openedAns, rawAnswer)
    }

    #endif

    func testExecRequestRejectsBadCommandAndNonObjectStdin() throws {
        let execPriv = try agreementKey(label: "server executor agreement")
        let execPub = try P256PublicKeySPKI(x963: Array(execPriv.publicKey.x963Representation))
        let devId = try deviceAId()

        XCTAssertThrowsError(
            try ExecRequestEnvelope.seal(
                deviceId: devId,
                executorAgreementPublicKey: execPub,
                command: "   ",
                stdinDocument: .object([])
            )
        ) { error in
            XCTAssertEqual(error as? ExecEnvelopeError, .badCommand)
        }

        XCTAssertThrowsError(
            try ExecRequestEnvelope.seal(
                deviceId: devId,
                executorAgreementPublicKey: execPub,
                command: "server status fixture-service --plan",
                stdinDocument: .array([])
            )
        ) { error in
            XCTAssertEqual(error as? ExecEnvelopeError, .badStdinDocument)
        }
    }

    func testHubActionBridgeSubmitsPollsAndOpensSignedAck() async throws {
        let execPriv = try agreementKey(label: "server executor agreement")
        let execPub = try P256PublicKeySPKI(x963: Array(execPriv.publicKey.x963Representation))
        let devARead = try agreementKey(label: "device A reading")
        let devAReadPub = try P256PublicKeySPKI(x963: Array(devARead.publicKey.x963Representation))
        let helperKey = try TestKeys.signingKey(label: TestKeys.Labels.serverHelper)
        let helperPub = try helperKey.publicKey
        let devId = try deviceAId()

        let ackBody = SignedAckBody(
            helperTrustListVersion: 1,
            closed: false,
            signedByCurrentKey: true,
            trustListSHA256: String(repeating: "b", count: 64),
            finalRefusals: [],
            at: SpecTime(text: "2026-12-19T05:00:00Z")!
        )
        let sig = try helperKey.sign(MusterMessagePrefix.signedAck + (try ackBody.toCanonicalValue().canonicalBytes()))
        let signedAck = try SignedAnswer(body: .ack(ackBody), keyId: helperPub.keyIdHex, signature: sig)
        let ackBytes = try signedAck.toCanonicalValue().canonicalBytes()
        let sealedAck = try ExecAnswerEnvelope.seal(
            deviceId: devId,
            deviceReadingPublicKey: devAReadPub,
            answerBytes: ackBytes
        )

        let reqIdHex = String(repeating: "11", count: 16)
        let submitJSON = #"{"request_id":"\#(reqIdHex)","device_id":"\#(devId)"}"#
        let pendingJSON = #"{"device_id":"\#(devId)","request_id":"\#(reqIdHex)","delivery":"pending"}"#
        let availableJSON = #"{"device_id":"\#(devId)","request_id":"\#(reqIdHex)","delivery":"available","completed_at":"2026-12-19T05:00:01Z","result_blob":"\#(Data(sealedAck).base64EncodedString())"}"#

        let transport = StubActionTransport(responses: [
            HubHTTPResponse(statusCode: 200, body: Data(submitJSON.utf8)),
            HubHTTPResponse(statusCode: 200, body: Data(pendingJSON.utf8)),
            HubHTTPResponse(statusCode: 200, body: Data(availableJSON.utf8)),
        ])
        let wire = try HubWireClient(
            baseURL: URL(string: "https://hub.example.test")!,
            bearerTokenProvider: { "fixture-bearer-token" },
            transport: transport
        )

        final class PendingBox: @unchecked Sendable {
            private let lock = NSLock()
            var value: PendingRecoverableRequest?
            func set(_ next: PendingRecoverableRequest) {
                lock.lock()
                defer { lock.unlock() }
                value = next
            }
        }
        let persistedBox = PendingBox()
        let bridge = try HubActionBridge(
            wireClient: wire,
            deviceId: devId,
            executorId: "fixture-executor-1",
            executorAgreementPublicKey: execPub,
            readingPrivateKeyProvider: { devARead },
            onPendingSubmission: { persistedBox.set($0) },
            maxPollAttempts: 3,
            pollIntervalNanoseconds: 0,
            randomBytesGenerator: { count in
                [UInt8](repeating: count == 16 ? 0x11 : 0x22, count: count)
            },
            sleep: { _ in }
        )

        let answer = try await bridge.fetchTrustAcknowledgement(CurrentTrustRequestDocument())
        XCTAssertEqual(answer, signedAck)
        XCTAssertNotNil(persistedBox.value)
        XCTAssertEqual(persistedBox.value?.requestId, reqIdHex)
        XCTAssertEqual(persistedBox.value?.resultToken, String(repeating: "22", count: 32))
        XCTAssertEqual(transport.requests.count, 3)
        XCTAssertEqual(transport.requests[0].method, "POST")
        XCTAssertEqual(transport.requests[0].url.path, "/v1/recoverable-jobs")

        // Verify the sealed blob in the POST body decrypts cleanly with the executor key.
        let postObj = try XCTUnwrap(
            JSONSerialization.jsonObject(with: XCTUnwrap(transport.requests[0].body)) as? [String: Any]
        )
        let blobB64 = try XCTUnwrap(postObj["blob"] as? String)
        let blobData = try XCTUnwrap(Data(base64Encoded: blobB64))
        let decrypted = try ExecRequestEnvelope.open(
            Array(blobData),
            expectedDeviceId: devId,
            executorAgreementPrivateKey: execPriv
        )
        XCTAssertEqual(decrypted.command, "muster trust-list current --plan")
    }

    func testHubActionBridgeRejectsUnsignedHelperKeyMissing() async throws {
        let execPriv = try agreementKey(label: "server executor agreement")
        let execPub = try P256PublicKeySPKI(x963: Array(execPriv.publicKey.x963Representation))
        let devARead = try agreementKey(label: "device A reading")
        let devAReadPub = try P256PublicKeySPKI(x963: Array(devARead.publicKey.x963Representation))
        let devId = try deviceAId()

        let refusal = SignedRefusalBody(
            errorCode: MusterErrorCode.helperKeyMissing.rawValue,
            reason: nil,
            shape: .unsignedHelperKeyMissing
        )
        let unsignedAnswer = try SignedAnswer(body: .refusal(refusal), keyId: nil, signature: nil)
        let sealedAnswer = try ExecAnswerEnvelope.seal(
            deviceId: devId,
            deviceReadingPublicKey: devAReadPub,
            answerBytes: try unsignedAnswer.toCanonicalValue().canonicalBytes()
        )
        let reqIdHex = String(repeating: "33", count: 16)
        let transport = StubActionTransport(responses: [
            HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"request_id":"\#(reqIdHex)","device_id":"\#(devId)"}"#.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"device_id":"\#(devId)","request_id":"\#(reqIdHex)","delivery":"available","completed_at":"2026-12-19T05:00:01Z","result_blob":"\#(Data(sealedAnswer).base64EncodedString())"}"#.utf8)
            ),
        ])
        let wire = try HubWireClient(
            baseURL: URL(string: "https://hub.example.test")!,
            bearerTokenProvider: { "fixture-bearer-token" },
            transport: transport
        )
        let bridge = try HubActionBridge(
            wireClient: wire,
            deviceId: devId,
            executorId: "fixture-executor-1",
            executorAgreementPublicKey: execPub,
            readingPrivateKeyProvider: { devARead },
            maxPollAttempts: 2,
            pollIntervalNanoseconds: 0,
            randomBytesGenerator: { count in [UInt8](repeating: count == 16 ? 0x33 : 0x44, count: count) },
            sleep: { _ in }
        )

        do {
            _ = try await bridge.fetchTrustAcknowledgement(CurrentTrustRequestDocument())
            XCTFail("Expected HubClientError.answerUnauthenticated")
        } catch let error as HubClientError {
            XCTAssertEqual(error, .answerUnauthenticated)
        }
    }
}
