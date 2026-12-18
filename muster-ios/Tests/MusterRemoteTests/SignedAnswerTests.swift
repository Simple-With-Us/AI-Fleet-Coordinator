import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

/// The signed-answer vectors of spec section 16: each parses strictly, its body
/// hashes to the printed canonical body SHA-256, the signature verifies with the
/// helper key, `keyId` is the fingerprint prefix, and the phone's plan check passes
/// on the plan. The encoders also rebuild the helper's bodies byte for byte.
final class SignedAnswerTests: XCTestCase {

    lazy var helperKey: P256PublicKeySPKI = {
        let key = try! TestKeys.signingKey(label: TestKeys.Labels.serverHelper)
        return try! key.publicKey
    }()

    func parseAnswer(_ json: String, file: StaticString = #filePath, line: UInt = #line) -> SignedAnswer {
        do {
            return try SignedAnswer.parse(Array(json.utf8))
        } catch {
            XCTFail("signed answer failed to parse: \(error)", file: file, line: line)
            preconditionFailure()
        }
    }

    func testSignedPlanForV1() throws {
        let answer = parseAnswer(SignedAnswerVectors.planV1)
        XCTAssertEqual(answer.kind, .plan)
        XCTAssertEqual(answer.keyId, "38fbd10025f412d0")
        XCTAssertEqual(try answer.bodySHA256Hex(), SignedAnswerBodyHashes.planV1)
        XCTAssertTrue(answer.verifies(with: helperKey), "the plan's signature verifies with the helper key")
        XCTAssertFalse(answer.verifies(with: try TestKeys.signingKey(label: "rogue helper (not enrolled)").publicKey))

        guard case .plan(let body) = answer.body else { return XCTFail("not a plan") }
        XCTAssertEqual(SignedPlanBody.contract, "muster-signed-plan/1")
        XCTAssertEqual(body.claimed.jobId, "job7k2m9q4x1")
        XCTAssertEqual(body.claimed.jobNonce, "0f1e2d3c4b5a69788796a5b4c3d2e1f0")
        XCTAssertEqual(body.claimed.deviceId, "d-ae9428d695e414bcefc0ef5b")
        XCTAssertEqual(body.host, "server")
        XCTAssertEqual(body.action, "restart")
        XCTAssertEqual(body.target, "fleet-server-status.timer")
        XCTAssertEqual(body.planSHA256, "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d")
        XCTAssertEqual(body.helperTrustListVersion, 1)
        XCTAssertEqual(body.issuedAt.text, "2026-11-07T20:59:50Z")
    }

    func testDoneResultForV1() throws {
        let answer = parseAnswer(SignedAnswerVectors.resultV1done)
        XCTAssertEqual(answer.kind, .result)
        XCTAssertEqual(try answer.bodySHA256Hex(), SignedAnswerBodyHashes.resultV1done)
        XCTAssertTrue(answer.verifies(with: helperKey))

        guard case .result(let body) = answer.body else { return XCTFail("not a result") }
        XCTAssertEqual(body.typedOutcome, .done)
        XCTAssertEqual(body.detail, "restarted")
        XCTAssertEqual(body.auditId, "a1b2c3d4")
        XCTAssertEqual(body.outputB64, nil)
        if case .approval(let jobId, let jobNonce, let approvalNonce, let deviceId, let planSHA) = body.identification {
            XCTAssertEqual(jobId, "job7k2m9q4x1")
            XCTAssertEqual(jobNonce, "0f1e2d3c4b5a69788796a5b4c3d2e1f0")
            XCTAssertEqual(approvalNonce, "a1b2c3d4e5f60718293a4b5c6d7e8f90")
            XCTAssertEqual(deviceId, "d-ae9428d695e414bcefc0ef5b")
            XCTAssertEqual(planSHA, "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d")
        } else {
            XCTFail("not an approval result")
        }
    }

    func testUnverifiedRefusalForV3() throws {
        let answer = parseAnswer(SignedAnswerVectors.refusalV3)
        XCTAssertEqual(try answer.bodySHA256Hex(), SignedAnswerBodyHashes.refusalV3)
        XCTAssertTrue(answer.verifies(with: helperKey))

        guard case .refusal(let body) = answer.body else { return XCTFail("not a refusal") }
        XCTAssertEqual(body.typedErrorCode, .badSignature)
        XCTAssertFalse(body.verified)
        guard case .refusal(.claimed(let claimed), let heldVersion, let refusedAt) = body.shape else { return XCTFail("not claimed") }
        XCTAssertEqual(heldVersion, 1)
        XCTAssertEqual(refusedAt.text, "2026-11-07T21:00:31Z")
        XCTAssertEqual(claimed.jobId, "job7k2m9q4x1")
        XCTAssertEqual(claimed.jobNonce, "0f1e2d3c4b5a69788796a5b4c3d2e1f0")
        XCTAssertEqual(claimed.approvalNonce, "a1b2c3d4e5f60718293a4b5c6d7e8f90")
        XCTAssertEqual(claimed.deviceId, "d-ae9428d695e414bcefc0ef5b")
        XCTAssertEqual(claimed.host, "server")
        XCTAssertEqual(claimed.action, "restart")
        XCTAssertEqual(claimed.target, "fleet-server-status.timer")
        XCTAssertEqual(claimed.planSHA256, "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d")
        XCTAssertFalse(claimed.isEmpty)
    }

    func testVerifiedRefusalForV6() throws {
        let answer = parseAnswer(SignedAnswerVectors.refusalV6)
        XCTAssertEqual(try answer.bodySHA256Hex(), SignedAnswerBodyHashes.refusalV6)
        XCTAssertTrue(answer.verifies(with: helperKey))

        guard case .refusal(let body) = answer.body else { return XCTFail("not a refusal") }
        XCTAssertEqual(body.typedErrorCode, .planMismatch)
        XCTAssertTrue(body.verified)
        guard case .refusal(.verified(let jobId, let jobNonce, let approvalNonce, let deviceId, let host, let action, let target, let planSHA), _, _) = body.shape else {
            return XCTFail("not verified")
        }
        XCTAssertEqual(jobId, "job7k2m9q4x1")
        XCTAssertEqual(jobNonce, "0f1e2d3c4b5a69788796a5b4c3d2e1f0")
        XCTAssertEqual(approvalNonce, "a1b2c3d4e5f60718293a4b5c6d7e8f90")
        XCTAssertEqual(deviceId, "d-ae9428d695e414bcefc0ef5b")
        XCTAssertEqual(host, "server")
        XCTAssertEqual(action, "restart")
        XCTAssertEqual(target, "fleet-server-status.timer")
        XCTAssertEqual(planSHA, "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d")
    }

    func testChainRefusalForT7IsNotFinal() throws {
        let answer = parseAnswer(SignedAnswerVectors.chainRefusalT7)
        XCTAssertEqual(try answer.bodySHA256Hex(), SignedAnswerBodyHashes.chainRefusalT7)
        XCTAssertTrue(answer.verifies(with: helperKey))

        guard case .refusal(let body) = answer.body else { return XCTFail("not a refusal") }
        XCTAssertEqual(body.typedErrorCode, .chainRefused)
        XCTAssertEqual(body.reason, "previous_hash")
        XCTAssertFalse(body.verified)
        guard case .chain(let entry, let version, _) = body.shape else { return XCTFail("not chain") }
        XCTAssertEqual(version, 1)
        XCTAssertEqual(entry?.version, 2)
        XCTAssertEqual(entry?.entrySHA256, TrustVectorEntryHashes.t7)
        XCTAssertEqual(entry?.final, false)
    }

    func testAcknowledgementAfterT2() throws {
        let answer = parseAnswer(SignedAnswerVectors.ackAfterT2)
        XCTAssertEqual(try answer.bodySHA256Hex(), SignedAnswerBodyHashes.ackAfterT2)
        XCTAssertTrue(answer.verifies(with: helperKey))

        guard case .ack(let body) = answer.body else { return XCTFail("not an ack") }
        XCTAssertEqual(body.helperTrustListVersion, 2)
        XCTAssertEqual(body.closed, false)
        XCTAssertEqual(body.signedByCurrentKey, true)
        XCTAssertEqual(body.trustListSHA256, "c2b6d904493faab638728e46b4e43adf939825611f70e3190671af90ee511024")
        XCTAssertEqual(body.finalRefusals, [])
        XCTAssertEqual(body.at.text, "2026-11-07T20:12:02Z")
    }

    func testAcknowledgementAfterT3ClosedList() throws {
        let answer = parseAnswer(SignedAnswerVectors.ackAfterT3)
        XCTAssertEqual(try answer.bodySHA256Hex(), SignedAnswerBodyHashes.ackAfterT3)
        XCTAssertTrue(answer.verifies(with: helperKey))

        guard case .ack(let body) = answer.body else { return XCTFail("not an ack") }
        XCTAssertEqual(body.helperTrustListVersion, 3)
        XCTAssertEqual(body.closed, true)
    }

    /// The acknowledgement with nothing held (a case without fixed bytes): version
    /// null first, then `closed` false, `signedByCurrentKey` false, both nulls.
    func testAcknowledgementWithNothingHeld() throws {
        let nothingHeldJSON = #"{"body":{"at":"2026-11-07T21:00:00Z","closed":false,"contract":"muster-signed-ack/1","finalRefusals":[],"helperTrustListVersion":null,"signedByCurrentKey":false,"trustListSHA256":null},"keyId":"38fbd10025f412d0","kind":"ack","protocol":"muster-helper/1","signature":"MEUCIQDFqIlO-vpC-wNdOSG5Ur01GaDAX4Dsx-rnrD4dPtbt5AIgCQNAsiX-Gogq0eugYSG74vfOHC-VsbzPPJrq7yCyXTw"}"#
        let answer = try SignedAnswer.parse(Array(nothingHeldJSON.utf8))
        guard case .ack(let body) = answer.body else { return XCTFail("not an ack") }
        // Every verifier branches on a null helperTrustListVersion first.
        XCTAssertEqual(body.helperTrustListVersion, nil)
        XCTAssertEqual(body.closed, false)
        XCTAssertEqual(body.signedByCurrentKey, false)
        XCTAssertEqual(body.trustListSHA256, nil)
        XCTAssertEqual(body.finalRefusals, [])
    }

    /// The one unsigned answer: `helper_key_missing`, which every verifier treats as
    /// unauthenticated.
    func testUnsignedHelperKeyMissingAnswer() throws {
        let json = #"{"body":{"contract":"muster-signed-refusal/1","errorCode":"helper_key_missing"},"keyId":null,"kind":"refusal","protocol":"muster-helper/1","signature":null}"#
        let answer = try SignedAnswer.parse(Array(json.utf8))
        guard case .refusal(let body) = answer.body else { return XCTFail("not a refusal") }
        XCTAssertEqual(body.typedErrorCode, .helperKeyMissing)
        guard case .unsignedHelperKeyMissing = body.shape else { return XCTFail("not the unsigned shape") }
        XCTAssertFalse(answer.verifies(with: helperKey))
        XCTAssertTrue(HubAnswerReader.isUnsignedHelperKeyMissing(answer))
    }

    // MARK: The encoders rebuild the helper's bodies byte for byte

    func testEncoderRebuildsThePlanBody() throws {
        // Take the plan string from the parsed vector answer and rebuild the body
        // from its fields; the encoder must reproduce the helper's exact bytes.
        let vector = parseAnswer(SignedAnswerVectors.planV1)
        guard case .plan(let vectorBody) = vector.body else { return XCTFail("not a plan") }
        let body = SignedPlanBody(
            claimed: try MusterJob(jobId: "job7k2m9q4x1", jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0", deviceId: "d-ae9428d695e414bcefc0ef5b"),
            host: "server",
            action: "restart",
            target: "fleet-server-status.timer",
            plan: vectorBody.plan,
            planSHA256: "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d",
            helperTrustListVersion: 1,
            issuedAt: SpecTime(text: "2026-11-07T20:59:50Z")!
        )
        let answer = try SignedAnswer(
            body: .plan(body),
            keyId: "38fbd10025f412d0",
            signature: vector.signature
        )
        XCTAssertEqual(try answer.bodySHA256Hex(), SignedAnswerBodyHashes.planV1)
        // The plan string is the plan's canonical bytes as a string, and it parses
        // and re-encodes to itself.
        let planBytes = Array(vectorBody.plan.utf8)
        XCTAssertEqual(Hex.encode(Array(SHA256.hash(data: Data(planBytes)))), vectorBody.planSHA256)
        XCTAssertEqual(try CanonicalParser.parse(planBytes).canonicalBytes(), planBytes)
    }

    func testEncoderRebuildsTheAckBodies() throws {
        let ackT2 = try SignedAnswer(
            body: .ack(SignedAckBody(
                helperTrustListVersion: 2,
                closed: false,
                signedByCurrentKey: true,
                trustListSHA256: "c2b6d904493faab638728e46b4e43adf939825611f70e3190671af90ee511024",
                finalRefusals: [],
                at: SpecTime(text: "2026-11-07T20:12:02Z")!
            )),
            keyId: "38fbd10025f412d0",
            signature: nil
        )
        XCTAssertEqual(try ackT2.bodySHA256Hex(), SignedAnswerBodyHashes.ackAfterT2)

        let ackT3 = try SignedAnswer(
            body: .ack(SignedAckBody(
                helperTrustListVersion: 3,
                closed: true,
                signedByCurrentKey: true,
                trustListSHA256: "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8",
                finalRefusals: [],
                at: SpecTime(text: "2026-11-07T20:22:02Z")!
            )),
            keyId: "38fbd10025f412d0",
            signature: nil
        )
        XCTAssertEqual(try ackT3.bodySHA256Hex(), SignedAnswerBodyHashes.ackAfterT3)
    }

    func testEncoderRebuildsTheRefusalBodies() throws {
        // The V3 refusal: unverified, all eight fields claimed.
        let refusalV3 = try SignedAnswer(
            body: .refusal(SignedRefusalBody(
                errorCode: "bad_signature",
                reason: nil,
                shape: .refusal(
                    identification: .claimed(RefusalClaimedFields(
                        jobId: "job7k2m9q4x1",
                        jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
                        approvalNonce: "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                        deviceId: "d-ae9428d695e414bcefc0ef5b",
                        host: "server",
                        action: "restart",
                        target: "fleet-server-status.timer",
                        planSHA256: "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d"
                    )),
                    helperTrustListVersion: 1,
                    refusedAt: SpecTime(text: "2026-11-07T21:00:31Z")!
                )
            )),
            keyId: "38fbd10025f412d0",
            signature: nil
        )
        XCTAssertEqual(try refusalV3.bodySHA256Hex(), SignedAnswerBodyHashes.refusalV3)

        // The V6 refusal: verified, every field top level.
        let refusalV6 = try SignedAnswer(
            body: .refusal(SignedRefusalBody(
                errorCode: "plan_mismatch",
                reason: nil,
                shape: .refusal(
                    identification: .verified(
                        jobId: "job7k2m9q4x1",
                        jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
                        approvalNonce: "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                        deviceId: "d-ae9428d695e414bcefc0ef5b",
                        host: "server",
                        action: "restart",
                        target: "fleet-server-status.timer",
                        planSHA256: "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d"
                    ),
                    helperTrustListVersion: 1,
                    refusedAt: SpecTime(text: "2026-11-07T21:00:31Z")!
                )
            )),
            keyId: "38fbd10025f412d0",
            signature: nil
        )
        XCTAssertEqual(try refusalV6.bodySHA256Hex(), SignedAnswerBodyHashes.refusalV6)

        // The chain refusal for T7: not final.
        let chainRefusal = try SignedAnswer(
            body: .refusal(SignedRefusalBody(
                errorCode: "chain_refused",
                reason: "previous_hash",
                shape: .chain(
                    entry: ChainRefusalEntry(
                        version: 2,
                        entrySHA256: TrustVectorEntryHashes.t7,
                        final: false
                    ),
                    helperTrustListVersion: 1,
                    refusedAt: SpecTime(text: "2026-11-07T20:11:00Z")!
                )
            )),
            keyId: "38fbd10025f412d0",
            signature: nil
        )
        XCTAssertEqual(try chainRefusal.bodySHA256Hex(), SignedAnswerBodyHashes.chainRefusalT7)
    }

    // MARK: The phone's plan check

    func testPhonePlanCheckPassesOnTheVectorPlan() throws {
        let answer = parseAnswer(SignedAnswerVectors.planV1)
        let checker = PlanChecker()
        let job = try MusterJob(
            jobId: "job7k2m9q4x1",
            jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
            deviceId: "d-ae9428d695e414bcefc0ef5b"
        )
        let plan = try checker.check(
            answer, job: job,
            host: "server", action: "restart", target: "fleet-server-status.timer",
            helperKey: helperKey
        )
        guard case .ops(let ops) = plan else { return XCTFail("not an ops plan") }
        XCTAssertEqual(ops.commands, [["/usr/bin/systemctl", "--user", "restart", "fleet-server-status.timer"]])
        XCTAssertEqual(ops.auditTarget, "fleet-server-status.timer")

        // Any failure means no Plan Review.
        let otherJob = try MusterJob(jobId: "otherjob0001", jobNonce: job.jobNonce, deviceId: job.deviceId)
        XCTAssertThrowsError(try checker.check(answer, job: otherJob, host: "server", action: "restart", target: "fleet-server-status.timer", helperKey: helperKey)) { error in
            XCTAssertEqual(error as? PlanCheckError, .claimedMismatch)
        }
        XCTAssertThrowsError(try checker.check(answer, job: job, host: "mac", action: "restart", target: "fleet-server-status.timer", helperKey: helperKey)) { error in
            XCTAssertEqual(error as? PlanCheckError, .fieldMismatch)
        }
        let rogueHelper = try TestKeys.signingKey(label: TestKeys.Labels.rogueHelper)
        XCTAssertThrowsError(try checker.check(answer, job: job, host: "server", action: "restart", target: "fleet-server-status.timer", helperKey: try rogueHelper.publicKey)) { error in
            XCTAssertEqual(error as? PlanCheckError, .signatureInvalid)
        }
        // A tampered plan no longer hashes to planSHA256. Re-signed by the real
        // helper key, so the signature check passes and the hash check is reached.
        guard case .plan(let originalBody) = answer.body else { return XCTFail() }
        let tamperedBody = SignedPlanBody(
            claimed: originalBody.claimed, host: originalBody.host, action: originalBody.action,
            target: originalBody.target, plan: "{\"action\":\"stop\"}",
            planSHA256: originalBody.planSHA256, helperTrustListVersion: originalBody.helperTrustListVersion,
            issuedAt: originalBody.issuedAt
        )
        let helperSigningKey = try TestKeys.signingKey(label: TestKeys.Labels.serverHelper)
        let tamperedSignedBytes = try MusterMessagePrefix.signedPlan + tamperedBody.toCanonicalValue().canonicalBytes()
        let tampered = try SignedAnswer(
            body: .plan(tamperedBody),
            keyId: (try helperSigningKey.publicKey).keyIdHex,
            signature: try helperSigningKey.sign(tamperedSignedBytes)
        )
        XCTAssertThrowsError(try checker.check(tampered, job: job, host: "server", action: "restart", target: "fleet-server-status.timer", helperKey: helperKey)) { error in
            XCTAssertEqual(error as? PlanCheckError, .planHashMismatch)
        }
    }

    /// A resource plan (`fleet-resource-plan/1`) parses and re-encodes too.
    func testResourcePlanRoundTrip() throws {
        let old = CanonicalValue.object([.init(key: "value", value: .int(4))])
        let new = CanonicalValue.object([.init(key: "value", value: .int(8))])
        let plan = CanonicalPlan.resource(.init(
            field: "yes.hourly-cap",
            old: old,
            new: new,
            revision: "9",
            auditTarget: "yes.hourly-cap"
        ))
        let bytes = try plan.toCanonicalValue().canonicalBytes()
        let parsed = try CanonicalPlan.parse(try CanonicalParser.parse(bytes))
        XCTAssertEqual(parsed, plan)
        XCTAssertEqual(try parsed.toCanonicalValue().canonicalBytes(), bytes)
    }

    /// A plan object carrying a repeated member is refused, never a trap:
    /// both plan shapes and the refusal claimed-fields shape build a lookup
    /// from the members, and each refuses duplicates before building it.
    func testDuplicatePlanKeysAreRefused() throws {
        let opsPlan = CanonicalPlan.ops(.init(
            scope: "server",
            action: "restart",
            target: "fleet-server-status.timer",
            commands: [["/usr/bin/systemctl", "--user", "restart", "fleet-server-status.timer"]],
            auditTarget: "fleet-server-status.timer"
        ))
        var members = try opsPlan.toCanonicalValue().requireObject()
        members.append(members[0])
        XCTAssertThrowsError(try CanonicalPlan.parse(.object(members)))
    }

    func testDuplicateClaimedFieldKeysAreRefused() {
        let value = CanonicalValue.object([
            .init(key: "jobId", value: .string("a")),
            .init(key: "jobId", value: .string("b")),
        ])
        XCTAssertThrowsError(try RefusalClaimedFields.parse(value))
    }

    // MARK: Typed refusal errors

    func testTypedRefusalErrorVocabulary() {
        let refusal = MusterRefusal(errorCode: .planRefused, reason: "revision_stale", verified: false)
        XCTAssertEqual(refusal.planRefusalReason, .revisionStale)
        XCTAssertNil(refusal.chainRefusalReason)
        let chain = MusterRefusal(errorCode: .chainRefused, reason: "reopen_unavailable", verified: false)
        XCTAssertEqual(chain.chainRefusalReason, .reopenUnavailable)
        XCTAssertEqual(chain.errorCode.rawValue, "chain_refused")
        // Unknown reason words survive as their own string.
        let unknown = MusterRefusal(errorCode: .planRefused, reason: "someday_reason", verified: false)
        XCTAssertNil(unknown.planRefusalReason)
        XCTAssertEqual(unknown.reason, "someday_reason")
    }

    /// Outcomes read by their words (spec section 13).
    func testOutcomeWords() {
        XCTAssertEqual(MusterOutcome(rawValue: "done"), .done)
        XCTAssertEqual(MusterOutcome(rawValue: "submitted"), .submitted)
        XCTAssertEqual(MusterOutcome(rawValue: "unknown"), .unknown)
        XCTAssertEqual(MusterOutcome(rawValue: "failed"), .failed)
        XCTAssertEqual(MusterOutcome(rawValue: "planned"), .planned)
        XCTAssertTrue(MusterOutcome.done.readsAsRan)
        XCTAssertTrue(MusterOutcome.submitted.readsAsRan)
        XCTAssertFalse(MusterOutcome.unknown.readsAsRan)
        XCTAssertFalse(MusterOutcome.failed.readsAsRan)
    }
}
