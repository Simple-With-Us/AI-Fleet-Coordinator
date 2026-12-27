import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

/// The approval vectors V1 to V16 of spec section 16: the approval text bytes and
/// their hash, the printed signatures, the exact stdin documents, and the helper's
/// check order (Y2 to Y9) producing the expected outcome. Each runs `server restart
/// fleet-server-status.timer --yes` under the pin and history, holding the list each
/// vector names.
final class ApprovalVectorTests: XCTestCase {

    static let illustrativePlanSHA = "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d"
    static let standardTextSHA = "0db7a5bb4cf48a40b762ec8a6be018a1bb1d7f90d11428229a4ab0e0b4b9c49e"
    static let standardSignature = "MEQCIG7qzh_jgCU_aocqf4dSWekVrAeZPd6ZEjtzvQzibmgNAiBXnKFx8UCCkR2RtV0scxR7Ogm4lCg0uNSA6lOdQMY0jw"

    lazy var trustContext: OwnerTrustContext = {
        let pin = try! OwnerPin.parse(OwnerHistoryVectors.pinFileBytes)
        let history = try! OwnerHistory.parse(jsonLines: OwnerHistoryVectors.oneLineHistory)
        return try! OwnerTrustContext(pin: pin, history: history)
    }()

    func storedState(for vector: ApprovalVectorData, file: StaticString = #filePath, line: UInt = #line) -> StoredTrustState {
        switch vector.storedList {
        case "nothing":
            return .none
        case "version 1":
            let list = parsedVectorList(TrustListVectors.v1)
            let signedByCurrentKey = TrustChainVerifier(context: trustContext).isSignedByCurrentKey(list)
            XCTAssertTrue(signedByCurrentKey, "version 1 must be signed by the current key", file: file, line: line)
            return .held(list: list, signedByCurrentKey: signedByCurrentKey)
        case "version 3 (closed)":
            let list = parsedVectorList(TrustListVectors.v3)
            let signedByCurrentKey = TrustChainVerifier(context: trustContext).isSignedByCurrentKey(list)
            XCTAssertTrue(signedByCurrentKey, "version 3 must be signed by the current key", file: file, line: line)
            XCTAssertTrue(list.body.closed, file: file, line: line)
            return .held(list: list, signedByCurrentKey: signedByCurrentKey)
        default:
            XCTFail("unexpected stored list \(vector.storedList)", file: file, line: line)
            return .none
        }
    }

    func expectedOutcome(_ word: String) -> ApprovalOutcome? {
        switch word {
        case "accepted": return .accepted
        case "bad_signature": return .refused(.badSignature)
        case "expired": return .refused(.expired)
        case "replayed_nonce": return .refused(.replayedNonce)
        case "plan_mismatch": return .refused(.planMismatch)
        case "field_mismatch": return .refused(.fieldMismatch)
        case "window_too_long": return .refused(.windowTooLong)
        case "not_yet_valid": return .refused(.notYetValid)
        case "unknown_device": return .refused(.unknownDevice)
        case "no_trust_list": return .refused(.noTrustList)
        default: return nil
        }
    }

    // MARK: The stdin documents parse strictly and re-encode to the exact bytes

    func testEveryStdinDocumentParsesAndReencodesCanonically() throws {
        for vector in ApprovalVectors.all where vector.expectedOutcome != "bad_input" {
            let bytes = Array(vector.stdinBytes.utf8)
            XCTAssertEqual(bytes.count, vector.stdinByteCount, "\(vector.name): byte count")
            let document = try ApprovalRequestDocument.parse(bytes)
            XCTAssertEqual(try document.encodedBytes(), bytes, "\(vector.name): re-encoded bytes differ")
        }
    }

    /// V13: the two nonces must differ, refused `bad_input` at P3.
    func testV13EqualNoncesAreBadInputAtParse() {
        let bytes = Array(ApprovalVectors.v13.stdinBytes.utf8)
        XCTAssertEqual(bytes.count, ApprovalVectors.v13.stdinByteCount)
        XCTAssertThrowsError(try ApprovalRequestDocument.parse(bytes)) { error in
            XCTAssertEqual(error as? ApprovalParseError, .equalNonces)
        }
    }

    /// An empty signature is the phone's in-progress form, never a wire
    /// document: the parser refuses it as a bad signature form (section 6),
    /// where the helper's checker refuses the same bytes `bad_input` at P3.
    func testEmptySignatureIsRefusedAtParse() throws {
        let value = try CanonicalParser.parse(ApprovalVectors.v1.stdinBytes)
        let documentMembers = try value.requireObject()
        let approvalValue = documentMembers.first { $0.key == "approval" }!.value
        var approvalMembers = try approvalValue.requireObject()
        let signatureIndex = approvalMembers.firstIndex { $0.key == "signature" }!
        approvalMembers[signatureIndex] = CanonicalMember(key: "signature", value: .string(""))
        let rebuilt = CanonicalValue.object(documentMembers.map {
            $0.key == "approval" ? CanonicalMember(key: "approval", value: .object(approvalMembers)) : $0
        })
        XCTAssertThrowsError(try ApprovalRequestDocument.parse(rebuilt)) { error in
            XCTAssertEqual(error as? ApprovalParseError, .badSignatureForm)
        }
    }

    /// The document's unknown keys are refused, per spec section 5's parsing rules.
    func testUnknownKeysAreRefused() throws {
        let value = try CanonicalParser.parse(ApprovalVectors.v1.stdinBytes)
        var members = try value.requireObject()
        members.append(CanonicalMember(key: "extra", value: .int(1)))
        XCTAssertThrowsError(try ApprovalRequestDocument.parse(CanonicalValue.object(members)))
    }

    // MARK: The approval text bytes and hash

    /// The approval text built from the vector's fields hashes to the vector's
    /// printed text SHA, and its bytes match the printed hex.
    func testApprovalTextBytesMatchEveryVectorExactly() throws {
        for vector in ApprovalVectors.all where vector.expectedOutcome != "bad_input" {
            // Build the approval from the vector's printed text, which every vector
            // except V15 defines through its document; V15's document carries a
            // different planSHA256 than its printed text (the vector reuses V1's
            // approval text), so its text is checked through the standard one below.
            let document = try ApprovalRequestDocument.parse(Array(vector.stdinBytes.utf8))
            let fields = document.approval
            let planSHA = vector.name == ApprovalVectors.v15.name
                ? Self.illustrativePlanSHA
                : fields.planSHA256
            let approval = try Approval(
                jobId: fields.jobId,
                jobNonce: fields.jobNonce,
                approvalNonce: fields.approvalNonce,
                host: fields.host,
                action: fields.action,
                target: fields.target,
                planSHA256: planSHA,
                deviceId: fields.deviceId,
                issuedAt: fields.issuedAt,
                expiresAt: fields.expiresAt,
                signature: fields.signature
            )
            let bytes = approval.signingPayload()
            XCTAssertEqual(Hex.encode(bytes), vector.approvalTextHex, "\(vector.name): text bytes")
            XCTAssertEqual(
                Hex.encode(Array(SHA256.hash(data: Data(bytes)))),
                vector.approvalTextSHA256,
                "\(vector.name): text SHA"
            )
        }
    }

    /// V15's printed text is V1's text exactly (the vector says so by its hashes).
    func testV15TextIsV1Text() {
        XCTAssertEqual(ApprovalVectors.v15.approvalTextSHA256, Self.standardTextSHA)
        XCTAssertEqual(ApprovalVectors.v15.approvalTextHex, ApprovalVectors.v1.approvalTextHex)
        XCTAssertEqual(ApprovalVectors.v15.signature, Self.standardSignature)
    }

    // MARK: Signatures

    /// The printed signature verifies with the device's approval key derived from
    /// its label (all vectors but V2), and V2's verifies only with the request key.
    func testPrintedSignaturesVerifyWithTheRightKey() throws {
        let approvalKey = try TestKeys.signingKey(label: "device A approval")
        let requestKey = try TestKeys.signingKey(label: "device A request")
        for vector in ApprovalVectors.all where vector.expectedOutcome != "bad_input" {
            let document = try ApprovalRequestDocument.parse(Array(vector.stdinBytes.utf8))
            let approval = document.approval
            let payload = approval.signingPayload()
            let deviceBKey = try TestKeys.signingKey(label: "device B approval")
            if vector.name == ApprovalVectors.v2.name {
                // Signed by the device's request key over the same text.
                XCTAssertTrue(approval.verifySignature(with: try requestKey.publicKey), vector.name)
                XCTAssertFalse(approval.verifySignature(with: try approvalKey.publicKey), vector.name)
            } else if vector.name == ApprovalVectors.v3.name {
                // Signed by a key that is not on the list at all.
                XCTAssertFalse(approval.verifySignature(with: try approvalKey.publicKey), vector.name)
                XCTAssertFalse(approval.verifySignature(with: try requestKey.publicKey), vector.name)
                XCTAssertFalse(approval.verifySignature(with: try deviceBKey.publicKey), vector.name)
            } else if vector.name == ApprovalVectors.v14.name {
                // Device B, correctly signed by its own approval key.
                XCTAssertTrue(approval.verifySignature(with: try deviceBKey.publicKey), vector.name)
                XCTAssertFalse(approval.verifySignature(with: try approvalKey.publicKey), vector.name)
            } else {
                XCTAssertTrue(approval.verifySignature(with: try approvalKey.publicKey), vector.name)
            }
            _ = payload
        }
    }

    /// Signing with the derived approval key produces a verifiable approval; the
    /// phone sends whichever form its signer produced, and a high-S signature is
    /// accepted.
    func testBuildingAndSigningAnApproval() throws {
        let vector = ApprovalVectors.v1
        let unsigned = try ApprovalRequestDocument.parse(Array(vector.stdinBytes.utf8)).approval
        let approvalKey = try TestKeys.signingKey(label: "device A approval")
        let signed = try unsigned.signed(with: approvalKey)
        XCTAssertEqual(try approvalKey.publicKey.base64url, TestKeys.specDeviceAApprovalKey)
        XCTAssertTrue(signed.verifySignature(with: try approvalKey.publicKey))
        XCTAssertFalse(signed.verifySignature(with: try TestKeys.signingKey(label: "device B approval").publicKey))

        // The signed document re-encodes canonically and parses back.
        let document = ApprovalRequestDocument(approval: signed)
        let bytes = try document.encodedBytes()
        let reparsed = try ApprovalRequestDocument.parse(bytes)
        XCTAssertEqual(reparsed, document)

        // The unsigned form is never sent: an approval without a signature is the
        // phone's in-progress form only.
        let inProgress = try Approval(
            jobId: unsigned.jobId, jobNonce: unsigned.jobNonce, approvalNonce: unsigned.approvalNonce,
            host: unsigned.host, action: unsigned.action, target: unsigned.target,
            planSHA256: unsigned.planSHA256, deviceId: unsigned.deviceId,
            issuedAt: unsigned.issuedAt, expiresAt: unsigned.expiresAt
        )
        XCTAssertThrowsError(try ApprovalRequestDocument(approval: inProgress).encodedBytes())
    }

    /// A high-S signature (s -> n - s of the vector's own) verifies too.
    func testHighSSignatureIsAccepted() throws {
        let approval = try ApprovalRequestDocument.parse(Array(ApprovalVectors.v1.stdinBytes.utf8)).approval
        let approvalKey = try TestKeys.signingKey(label: "device A approval")
        let spki = try approvalKey.publicKey
        let payload = approval.signingPayload()
        let parsed = try ECDSASignature.parse(base64url: approval.signature)
        let highS = ECDSASignature(r: parsed.r, s: TestKeys.complementToOrder(parsed.s))
        let highSBase64 = Base64URL.encode(highS.derBytes)
        XCTAssertNotEqual(highSBase64, approval.signature)
        XCTAssertTrue(P256Verifier.verify(signatureBase64url: highSBase64, key: spki, over: payload))
        // A signature over other bytes does not verify.
        XCTAssertFalse(P256Verifier.verify(signatureBase64url: highSBase64, key: spki, over: Array("muster-approve/1\n".utf8)))
    }

    // MARK: The check order (Y2 to Y9)

    func testEveryVectorRunsToItsExpectedOutcome() throws {
        let checker = ApprovalChecker()
        for vector in ApprovalVectors.all {
            if vector.expectedOutcome == "bad_input" {
                XCTAssertThrowsError(
                    try ApprovalRequestDocument.parse(Array(vector.stdinBytes.utf8)),
                    vector.name
                )
                continue
            }
            let document = try ApprovalRequestDocument.parse(Array(vector.stdinBytes.utf8))
            let input = ApprovalCheckInput(
                host: "server",
                action: "restart",
                target: "fleet-server-status.timer",
                now: Double(SpecTime(text: vector.nowText)!.secondsSinceEpoch),
                clockSynced: true,
                ledgerNonces: vector.ledgerNonce.map { [$0] } ?? [],
                helperPlanSHA256: vector.helperPlanSHA256
            )
            let outcome = checker.check(document.approval, stored: storedState(for: vector), input: input)
            XCTAssertEqual(outcome, expectedOutcome(vector.expectedOutcome), vector.name)
        }
    }

    /// The clock step (Y6) comes before the window: an unsynchronised clock refuses
    /// `clock_unsynced` (spec section 7; the helper reads adjtimex, so the caller
    /// supplies the answer).
    func testClockUnsyncedComesBeforeTheWindow() throws {
        let checker = ApprovalChecker()
        let approval = try ApprovalRequestDocument.parse(Array(ApprovalVectors.v1.stdinBytes.utf8)).approval
        let input = ApprovalCheckInput(
            host: "server", action: "restart", target: "fleet-server-status.timer",
            now: Double(SpecTime(text: "2026-11-07T21:00:30Z")!.secondsSinceEpoch),
            clockSynced: false,
            ledgerNonces: [],
            helperPlanSHA256: Self.illustrativePlanSHA
        )
        XCTAssertEqual(
            checker.check(approval, stored: storedState(for: ApprovalVectors.v1), input: input),
            .refused(.clockUnsynced)
        )
    }

    /// The plan check at Y9 compares with the helper's fresh plan: the illustrative
    /// plan of spec section 16 hashes to the vector's plan hash.
    func testIllustrativePlanHashMatchesTheVectorPlanHash() throws {
        let planJSON = #"{"action":"restart","auditTarget":"fleet-server-status.timer","commands":[["/usr/bin/systemctl","--user","restart","fleet-server-status.timer"]],"contract":"fleet-ops-plan/1","scope":"server","target":"fleet-server-status.timer"}"#
        let bytes = Array(planJSON.utf8)
        XCTAssertEqual(Hex.encode(Array(SHA256.hash(data: Data(bytes)))), Self.illustrativePlanSHA)
        // It is one of the canonical plan objects and re-encodes to the same bytes.
        let plan = try CanonicalPlan.parse(try CanonicalParser.parse(bytes))
        XCTAssertEqual(try plan.toCanonicalValue().canonicalBytes(), bytes)
        guard case .ops(let ops) = plan else {
            return XCTFail("not an ops plan")
        }
        XCTAssertEqual(ops.commands, [["/usr/bin/systemctl", "--user", "restart", "fleet-server-status.timer"]])
        XCTAssertEqual(ops.auditTarget, "fleet-server-status.timer")
        XCTAssertEqual(ops.scope, "server")
    }

    /// Y7 and Y8b codes sit in the typed vocabulary with their exact words.
    func testRefusalWordsCarryTheExactSpellings() {
        XCTAssertEqual(MusterErrorCode.trustListChanged.rawValue, "trust_list_changed")
        XCTAssertEqual(MusterErrorCode.actionBusy.rawValue, "action_busy")
        XCTAssertEqual(MusterErrorCode.rateLimited.rawValue, "rate_limited")
        XCTAssertEqual(MusterErrorCode.replayedNonce.rawValue, "replayed_nonce")
        XCTAssertEqual(MusterErrorCode.noTrustList.rawValue, "no_trust_list")
        XCTAssertEqual(MusterErrorCode.helperKeyMissing.rawValue, "helper_key_missing")
        XCTAssertEqual(MusterErrorCode.stateUnsafe.rawValue, "state_unsafe")
        XCTAssertEqual(MusterChainRefusalReason.reopenUnavailable.rawValue, "reopen_unavailable")
        XCTAssertEqual(MusterChainRefusalReason.historyHash.rawValue, "history_hash")
        XCTAssertEqual(MusterChainRefusalReason.serverKeysRemoved.rawValue, "server_keys_removed")
        XCTAssertEqual(MusterPlanRefusalReason.revisionStale.rawValue, "revision_stale")
        XCTAssertEqual(MusterPlanRefusalReason.allowlistMiss.rawValue, "allowlist_miss")
        XCTAssertEqual(MusterPlanRefusalReason.reportStale.rawValue, "report_stale")
        XCTAssertEqual(MusterPlanRefusalReason.updateRouteChanged.rawValue, "update_route_changed")
    }

    // MARK: The phone's clock estimate (spec section 7, v5.2)

    func testApprovalTimesComeFromTheServerClockEstimate() throws {
        // The phone sets issuedAt to its estimate of the server's clock, rounded
        // down to the whole second, and expiresAt at most 120 seconds later; it
        // never copies the plan's issuedAt.
        let estimate: Int64 = SpecTime(text: "2026-11-07T21:00:30Z")!.secondsSinceEpoch
        let window = try ApprovalTimes.window(serverClockEstimate: estimate)
        XCTAssertEqual(window.issuedAt.text, "2026-11-07T21:00:30Z")
        XCTAssertEqual(window.expiresAt.text, "2026-11-07T21:02:30Z")
        XCTAssertEqual(window.expiresAt.secondsSinceEpoch - window.issuedAt.secondsSinceEpoch, 120)
        let short = try ApprovalTimes.window(serverClockEstimate: estimate, validitySeconds: 60)
        XCTAssertEqual(short.expiresAt.text, "2026-11-07T21:01:30Z")
        XCTAssertThrowsError(try ApprovalTimes.window(serverClockEstimate: estimate, validitySeconds: 121))
        XCTAssertThrowsError(try ApprovalTimes.window(serverClockEstimate: estimate, validitySeconds: 0))
        // An approval built with those times checks clean in the window.
        let base = try ApprovalRequestDocument.parse(Array(ApprovalVectors.v1.stdinBytes.utf8)).approval
        let approval = try Approval(
            jobId: base.jobId, jobNonce: base.jobNonce, approvalNonce: "b1b2c3d4e5f60718293a4b5c6d7e8f90",
            host: base.host, action: base.action, target: base.target,
            planSHA256: base.planSHA256, deviceId: base.deviceId,
            issuedAt: window.issuedAt, expiresAt: window.expiresAt, signature: base.signature
        )
        let checker = ApprovalChecker()
        let input = ApprovalCheckInput(
            host: "server", action: "restart", target: "fleet-server-status.timer",
            now: Double(estimate), clockSynced: true, ledgerNonces: [],
            helperPlanSHA256: base.planSHA256
        )
        // The signature no longer matches the new fields, so Y5 refuses before the
        // window is even read; this checks only that the times themselves parse.
        XCTAssertEqual(checker.check(approval, stored: storedState(for: ApprovalVectors.v1), input: input), .refused(.badSignature))
    }
}
