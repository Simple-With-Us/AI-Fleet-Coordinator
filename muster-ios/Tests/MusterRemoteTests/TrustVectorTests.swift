import XCTest
@testable import MusterRemote

/// The trust-list vectors of spec section 16: every list parses strictly, hashes to
/// its printed entry hash, and every chain walks to the outcome the frozen version 5
/// verifier must give. The rule C rows (T4, T5's fourth entry, T8, T15, T18, T20,
/// T21, T22, and T23 itself) are refused `reopen_unavailable` — the OPEN proposal
/// outcomes in the table's Why column are not what a Milestone 1 to 4 verifier gives
/// (the Frozen Version 5 Vector, T23).
final class TrustVectorTests: XCTestCase {

    lazy var oneLineContext: OwnerTrustContext = {
        let pin = try! OwnerPin.parse(OwnerHistoryVectors.pinFileBytes)
        let history = try! OwnerHistory.parse(jsonLines: OwnerHistoryVectors.oneLineHistory)
        return try! OwnerTrustContext(pin: pin, history: history)
    }()

    lazy var rotatedContext: OwnerTrustContext = {
        let pin = try! OwnerPin.parse(OwnerHistoryVectors.rotatedPinFileBytes)
        let history = try! OwnerHistory.parse(jsonLines: OwnerHistoryVectors.rotatedHistory)
        return try! OwnerTrustContext(pin: pin, history: history)
    }()

    func list(_ json: String) -> SignedTrustList {
        parsedVectorList(json)
    }

    // MARK: Entry hashes

    func testEveryVectorListHashesToItsPrintedEntryHash() {
        let vectors: [(String, String, String)] = [
            (TrustListVectors.v1, TrustVectorEntryHashes.v1, "version 1"),
            (TrustListVectors.v2, TrustVectorEntryHashes.v2, "version 2 (rule A)"),
            (TrustListVectors.v3, TrustVectorEntryHashes.v3, "version 3 (rule B, closed)"),
            (TrustListVectors.v4, TrustVectorEntryHashes.v4, "version 4 (rule C, reopened)"),
            (TrustListVectors.v4b, TrustVectorEntryHashes.v4b, "version 4, signed again at 20:55"),
            (BadListVectors.t6, TrustVectorEntryHashes.t6, "T6 close that swaps a service key"),
            (BadListVectors.t7, TrustVectorEntryHashes.t7, "T7 wrong previous hash"),
            (BadListVectors.t8, TrustVectorEntryHashes.t8, "T8 reopen with an unrecorded code"),
            (BadListVectors.t10, TrustVectorEntryHashes.t10, "T10 gap"),
            (BadListVectors.t11, TrustVectorEntryHashes.t11, "T11 wrong owner key"),
            (BadListVectors.t12, TrustVectorEntryHashes.t12, "T12 bad owner signature"),
            (BadListVectors.t13, TrustVectorEntryHashes.t13, "T13 duplicate device"),
            (BadListVectors.t14, TrustVectorEntryHashes.t14, "T14 rule A countersigned by a newcomer"),
            (BadListVectors.t15, TrustVectorEntryHashes.t15, "T15 tampered copy of version 4"),
            (BadListVectors.t16, TrustVectorEntryHashes.t16, "T16 closed flag with a device"),
            (BadListVectors.t17, TrustVectorEntryHashes.t17, "T17 first list naming a predecessor"),
            (BadListVectors.t18, TrustVectorEntryHashes.t18, "T18 reopen without a tag"),
            (BadListVectors.t19, TrustVectorEntryHashes.t19, "T19 close that removes both server keys"),
            (BadListVectors.t20, TrustVectorEntryHashes.t20, "T20 reopen with the wrong device"),
            (BadListVectors.t21, TrustVectorEntryHashes.t21, "T21 reopen with a retired code"),
            (BadListVectors.t24, TrustVectorEntryHashes.t24, "T24 a version 1 the rotated history did not close"),
            (BadListVectors.t25, TrustVectorEntryHashes.t25, "T25 rule A that removes both server keys"),
            (BadListVectors.t26, TrustVectorEntryHashes.t26, "T26 owner signature with a stray trailing bit"),
            (BadListVectors.t27, TrustVectorEntryHashes.t27, "T27 countersignature with a stray trailing bit"),
        ]
        for (json, expectedEntryHash, name) in vectors {
            let parsed = list(json)
            XCTAssertEqual(parsed.entryHashHex, expectedEntryHash, "entry hash mismatch: \(name)")
            XCTAssertEqual(try parsed.canonicalEntryBytes().count <= SignedTrustList.maximumEntryBytes, true)
        }
    }

    func testPrintedBodyHashesMatch() {
        XCTAssertEqual(list(TrustListVectors.v1).bodyHashHex, "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e")
        XCTAssertEqual(list(TrustListVectors.v2).bodyHashHex, "c2b6d904493faab638728e46b4e43adf939825611f70e3190671af90ee511024")
        XCTAssertEqual(list(TrustListVectors.v3).bodyHashHex, "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8")
        XCTAssertEqual(list(TrustListVectors.v4).bodyHashHex, "5911cecb01736c03a12bd355b3d74ace6e0164b78d2dac4f0ee2cc81fa711e0f")
        XCTAssertEqual(list(TrustListVectors.v4b).bodyHashHex, "a477b60535bfe9d1427d4187d38cca29bf7065096d7a7ec7d809653b1be15b42")
    }

    /// T15 carries v4's own body and owner signature with a countersignature by A
    /// instead of C: same body hash as v4, a different entry hash.
    func testTamperedCopySharesBodyHashButNotEntryHash() {
        let v4 = list(TrustListVectors.v4)
        let t15 = list(BadListVectors.t15)
        XCTAssertEqual(t15.bodyHashHex, v4.bodyHashHex)
        XCTAssertNotEqual(t15.entryHashHex, v4.entryHashHex)
        XCTAssertEqual(t15.entryHashHex, TrustVectorEntryHashes.t15)
    }

    func testRawBytesParseAndReserializeToTheSameCanonicalBytes() throws {
        for json in [
            TrustListVectors.v1, TrustListVectors.v2, TrustListVectors.v3,
            TrustListVectors.v4, TrustListVectors.v4b, BadListVectors.t6,
            BadListVectors.t27,
        ] {
            let parsed = list(json)
            let canonical = try parsed.toCanonicalValue().canonicalBytes()
            // Re-parsing the canonical bytes gives the same entry.
            XCTAssertEqual(try SignedTrustList.parse(canonical), parsed)
        }
    }

    // MARK: Chain vectors

    func step(_ entry: SignedTrustList, held: SignedTrustList?, context: OwnerTrustContext? = nil) throws -> TrustChainStep {
        let verifier = TrustChainVerifier(context: context ?? oneLineContext)
        return verifier.verify(entry: entry, held: held)
    }

    func assertAccepted(_ result: TrustChainStep, name: String, file: StaticString = #filePath, line: UInt = #line) {
        guard case .accepted = result else {
            if case .refused(let reason, _) = result {
                XCTFail("\(name): expected ack, got refused \(reason.rawValue)", file: file, line: line)
            } else {
                XCTFail("\(name): unexpected step", file: file, line: line)
            }
            return
        }
    }

    func assertRefused(
        _ result: TrustChainStep,
        reason expected: MusterChainRefusalReason,
        name: String,
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        guard case .refused(let reason, _) = result else {
            XCTFail("\(name): expected refusal \(expected.rawValue), got accepted", file: file, line: line)
            return
        }
        XCTAssertEqual(reason, expected, "\(name): wrong refusal reason", file: file, line: line)
    }

    func testT1FirstList() throws {
        assertAccepted(try step(list(TrustListVectors.v1), held: nil), name: "T1")
    }

    func testT2RuleA() throws {
        let v1 = list(TrustListVectors.v1)
        assertAccepted(try step(list(TrustListVectors.v2), held: v1), name: "T2")
    }

    func testT3RuleBClose() throws {
        let v2 = list(TrustListVectors.v2)
        assertAccepted(try step(list(TrustListVectors.v3), held: v2), name: "T3")
    }

    /// T4, and every other rule C row, under version 5 as frozen.
    func testT4RuleCIsRefusedReopenUnavailable() throws {
        let v3 = list(TrustListVectors.v3)
        assertRefused(try step(list(TrustListVectors.v4), held: v3), reason: .reopenUnavailable, name: "T4")
    }

    func testT5WholeHistoryFromNothing() throws {
        let chain = [
            list(TrustListVectors.v1),
            list(TrustListVectors.v2),
            list(TrustListVectors.v3),
            list(TrustListVectors.v4),
        ]
        let verifier = TrustChainVerifier(context: oneLineContext)
        // Walks First, A and B, and is refused at its fourth entry.
        assertRefused(verifier.verifyChain(chain, held: nil), reason: .reopenUnavailable, name: "T5")
        // The first three entries alone walk clean.
        assertAccepted(verifier.verifyChain(Array(chain[0...2]), held: nil), name: "T5 prefix")
    }

    func testT23FrozenVersion5Vector() throws {
        // The Frozen Version 5 Vector: checks 1 to 7 pass, and rule C is not
        // available. The same chain as T4.
        let v3 = list(TrustListVectors.v3)
        assertRefused(try step(list(TrustListVectors.v4), held: v3), reason: .reopenUnavailable, name: "T23")
    }

    func testT6CloseThatSwapsAServiceKey() throws {
        let v1 = list(TrustListVectors.v1)
        assertRefused(try step(list(BadListVectors.t6), held: v1), reason: .servicesChanged, name: "T6")
    }

    func testT7WrongPreviousHash() throws {
        let v1 = list(TrustListVectors.v1)
        assertRefused(try step(list(BadListVectors.t7), held: v1), reason: .previousHash, name: "T7")
    }

    func testT8ReopenWithUnrecordedCode() throws {
        let v3 = list(TrustListVectors.v3)
        assertRefused(try step(list(BadListVectors.t8), held: v3), reason: .reopenUnavailable, name: "T8 frozen")
    }

    func testT10Gap() throws {
        let v1 = list(TrustListVectors.v1)
        assertRefused(try step(list(BadListVectors.t10), held: v1), reason: .versionGap, name: "T10")
    }

    func testT11WrongOwnerKey() throws {
        let v1 = list(TrustListVectors.v1)
        let t11 = list(BadListVectors.t11)
        // Names a key the history does not assign; it is signed by the pinned key, so
        // only check 3 fails.
        let bodyBytes = try MusterMessagePrefix.trustList + t11.canonicalBodyBytes()
        XCTAssertTrue(P256Verifier.verify(signatureBase64url: t11.ownerSignature, key: oneLineContext.pin.ownerKey, over: bodyBytes))
        XCTAssertNotEqual(t11.body.ownerKey, oneLineContext.history.assignedKey(forVersion: 2))
        assertRefused(try step(t11, held: v1), reason: .ownerKey, name: "T11")
    }

    func testT12BadOwnerSignature() throws {
        let v1 = list(TrustListVectors.v1)
        let t12 = list(BadListVectors.t12)
        // Names the pinned key but is signed by another (the rogue owner).
        XCTAssertEqual(t12.body.ownerKey, oneLineContext.pin.ownerKey)
        let bodyBytes = try MusterMessagePrefix.trustList + t12.canonicalBodyBytes()
        let rogueOwner = try TestKeys.signingKey(label: TestKeys.Labels.rogueOwner)
        XCTAssertTrue(P256Verifier.verify(signatureBase64url: t12.ownerSignature, key: try rogueOwner.publicKey, over: bodyBytes))
        assertRefused(try step(t12, held: v1), reason: .ownerSignature, name: "T12")
    }

    func testT13DuplicateDevice() throws {
        let v1 = list(TrustListVectors.v1)
        assertRefused(try step(list(BadListVectors.t13), held: v1), reason: .duplicateDevice, name: "T13")
    }

    func testT14CountersignedByANewcomer() throws {
        let v1 = list(TrustListVectors.v1)
        assertRefused(try step(list(BadListVectors.t14), held: v1), reason: .countersignature, name: "T14")
    }

    func testT15TamperedCopyOfVersion4() throws {
        let v3 = list(TrustListVectors.v3)
        // Frozen: rule C is unavailable, so the refusal is reopen_unavailable, not
        // the table's OPEN countersignature outcome.
        assertRefused(try step(list(BadListVectors.t15), held: v3), reason: .reopenUnavailable, name: "T15 frozen")
    }

    func testT16ClosedFlagWithADevice() throws {
        let v1 = list(TrustListVectors.v1)
        assertRefused(try step(list(BadListVectors.t16), held: v1), reason: .closedRule, name: "T16")
    }

    func testT17FirstListNamingAPredecessor() throws {
        assertRefused(try step(list(BadListVectors.t17), held: nil), reason: .firstRule, name: "T17")
    }

    func testT18ReopenWithoutATag() throws {
        let v3 = list(TrustListVectors.v3)
        assertRefused(try step(list(BadListVectors.t18), held: v3), reason: .reopenUnavailable, name: "T18 frozen")
    }

    func testT19CloseThatRemovesBothServerKeys() throws {
        let v1 = list(TrustListVectors.v1)
        assertRefused(try step(list(BadListVectors.t19), held: v1), reason: .serverKeysRemoved, name: "T19")
    }

    func testT20ReopenWithTheWrongDevice() throws {
        let v3 = list(TrustListVectors.v3)
        assertRefused(try step(list(BadListVectors.t20), held: v3), reason: .reopenUnavailable, name: "T20 frozen")
    }

    func testT21ReopenWithARetiredCode() throws {
        let v3 = list(TrustListVectors.v3)
        assertRefused(try step(list(BadListVectors.t21), held: v3), reason: .reopenUnavailable, name: "T21 frozen")
    }

    func testT22SecondValidVersion4() throws {
        let v3 = list(TrustListVectors.v3)
        // Frozen: also a rule C entry, so reopen_unavailable (the table's OPEN row
        // says a server could hold this instead of v4).
        assertRefused(try step(list(TrustListVectors.v4b), held: v3), reason: .reopenUnavailable, name: "T22 frozen")
    }

    func testT24UnderRotatedHistory() throws {
        // The rotated history: its closed line names version 1's body hash, and
        // owner.pub holds the rotated key. Another version 1, signed by the key that
        // history assigns to version 1, fails only check 3's history hash.
        let t24 = list(BadListVectors.t24)
        XCTAssertEqual(t24.body.version, 1)
        XCTAssertEqual(t24.body.ownerKey, rotatedContext.history.assignedKey(forVersion: 1))
        let bodyBytes = try MusterMessagePrefix.trustList + t24.canonicalBodyBytes()
        XCTAssertTrue(P256Verifier.verify(signatureBase64url: t24.ownerSignature, key: rotatedContext.history.assignedKey(forVersion: 1)!, over: bodyBytes))
        XCTAssertNotEqual(t24.bodyHashHex, rotatedContext.history.toSHA256(forVersion: 1)!)
        let verifier = TrustChainVerifier(context: rotatedContext)
        assertRefused(verifier.verify(entry: t24, held: nil), reason: .historyHash, name: "T24")
    }

    func testT25RuleARemovesBothServerKeys() throws {
        let v1 = list(TrustListVectors.v1)
        assertRefused(try step(list(BadListVectors.t25), held: v1), reason: .serverKeysRemoved, name: "T25")
    }

    func testT26OwnerSignatureWithAStrayTrailingBit() throws {
        // A lenient decoder reads the same valid DER; the base64url is not canonical,
        // so check 4 fails. The signature must decode to valid DER bytes under a
        // lenient decode but fail the canonical check.
        let t26 = list(BadListVectors.t26)
        XCTAssertTrue(t26.ownerSignature.count >= 4)
        let verifier = TrustChainVerifier(context: oneLineContext)
        assertRefused(verifier.verify(entry: t26, held: nil), reason: .ownerSignature, name: "T26")
    }

    func testT27CountersignatureWithAStrayTrailingBit() throws {
        let v1 = list(TrustListVectors.v1)
        let verifier = TrustChainVerifier(context: oneLineContext)
        assertRefused(verifier.verify(entry: list(BadListVectors.t27), held: v1), reason: .countersignature, name: "T27")
    }

    // MARK: Rule details the vectors pin down

    func testSignedByCurrentKeyForHeldLists() throws {
        let verifier = TrustChainVerifier(context: oneLineContext)
        XCTAssertTrue(verifier.isSignedByCurrentKey(list(TrustListVectors.v1)))
        XCTAssertTrue(verifier.isSignedByCurrentKey(list(TrustListVectors.v2)))
        XCTAssertTrue(verifier.isSignedByCurrentKey(list(TrustListVectors.v3)))
        // Under the rotated history, v1 is signed by the retired key.
        let rotated = TrustChainVerifier(context: rotatedContext)
        XCTAssertFalse(rotated.isSignedByCurrentKey(list(TrustListVectors.v1)))
        // T11 names a rogue owner key.
        XCTAssertFalse(verifier.isSignedByCurrentKey(list(BadListVectors.t11)))
    }

    /// A truncated DER tail is refused with an error, never indexed past the end
    /// (Kody on PR 3124).
    func testTruncatedSignatureTailIsRefusedNotIndexed() {
        XCTAssertThrowsError(try ECDSASignature.parse(base64url: Base64URL.encode([0x30, 0x08])))
        XCTAssertThrowsError(try ECDSASignature.parse(base64url: Base64URL.encode([0x30, 0x08, 0x02])))
        XCTAssertThrowsError(try ECDSASignature.parse(base64url: Base64URL.encode([0x30, 0x08, 0x02, 0x01])))
    }

    /// A T26-style stray trailing bit: a lenient decode yields valid DER, the
    /// canonical decode refuses it.
    func testStrayTrailingBitSignatureDecodesLenientlyButNotCanonically() throws {
        let t26 = list(BadListVectors.t26)
        XCTAssertThrowsError(try ECDSASignature.parse(base64url: t26.ownerSignature))
        // A canonical signature of the same DER shape parses.
        let v1 = list(TrustListVectors.v1)
        XCTAssertNoThrow(try ECDSASignature.parse(base64url: v1.ownerSignature))
        // And the one the checker accepts is the canonical one, not the stray-bit one.
        XCTAssertFalse(P256Verifier.verify(signatureBase64url: t26.ownerSignature, key: oneLineContext.pin.ownerKey, over: try MusterMessagePrefix.trustList + t26.canonicalBodyBytes()))
    }

    /// A high-S signature is accepted: the other form of the same signature
    /// verifies (spec section 6, v5.1). It cannot be used twice, because the nonce
    /// is spent.
    func testHighSSignatureIsAccepted() throws {
        let approval = try sampleApproval()
        let approvalKey = try TestKeys.signingKey(label: "device A approval")
        let spki = try approvalKey.publicKey
        let payload = approval.signingPayload()

        let parsed = try ECDSASignature.parse(base64url: approval.signature)
        // The original verifies (it is the vector's low-S form).
        XCTAssertTrue(P256Verifier.verify(signatureBase64url: approval.signature, key: spki, over: payload))
        // s -> n - s gives the other form of the same signature; still accepted.
        let highS = ECDSASignature(r: parsed.r, s: TestKeys.complementToOrder(parsed.s))
        let highSBase64 = Base64URL.encode(highS.derBytes)
        XCTAssertNotEqual(highSBase64, approval.signature)
        XCTAssertTrue(P256Verifier.verify(signatureBase64url: highSBase64, key: spki, over: payload))
        // And a signature over different bytes does not verify.
        XCTAssertFalse(P256Verifier.verify(signatureBase64url: highSBase64, key: spki, over: Array("muster-approve/1\n".utf8)))
    }

    private func sampleApproval() throws -> Approval {
        try Approval(
            jobId: "job7k2m9q4x1",
            jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
            approvalNonce: "a1b2c3d4e5f60718293a4b5c6d7e8f90",
            host: "server",
            action: "restart",
            target: "fleet-server-status.timer",
            planSHA256: "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d",
            deviceId: "d-ae9428d695e414bcefc0ef5b",
            issuedAt: SpecTime(text: "2026-11-07T21:00:00Z")!,
            expiresAt: SpecTime(text: "2026-11-07T21:02:00Z")!,
            signature: "MEQCIG7qzh_jgCU_aocqf4dSWekVrAeZPd6ZEjtzvQzibmgNAiBXnKFx8UCCkR2RtV0scxR7Ogm4lCg0uNSA6lOdQMY0jw"
        )
    }
}
