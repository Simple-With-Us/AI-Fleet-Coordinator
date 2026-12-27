import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

final class KeyDerivationTests: XCTestCase {

    /// Every printed test key derives from its label exactly as the spec says: the
    /// scalar is `int(SHA-256("muster test key " + label)) mod (n - 1) + 1`, and the
    /// fingerprint of its SubjectPublicKeyInfo matches the spec's.
    func testEveryPrintedFingerprintMatches() throws {
        for (label, expectedFingerprint) in TestKeys.expectedFingerprints {
            let key = try TestKeys.signingKey(label: label)
            let spki = try key.publicKey
            XCTAssertEqual(spki.fingerprintHex, expectedFingerprint, "fingerprint mismatch for label \(label)")
            XCTAssertEqual(spki.spkiBytes.count, 91)
            XCTAssertEqual(spki.x963Bytes.count, 65)
            XCTAssertEqual(spki.x963Bytes[0], 0x04)
        }
    }

    /// The derived public halves equal the base64url strings printed in the spec.
    func testDerivedPublicHalvesMatchThePrintedKeys() throws {
        let expectations: [(String, String)] = [
            (TestKeys.Labels.owner, TestKeys.specOwnerKey),
            (TestKeys.Labels.ownerAfterRotation, TestKeys.specOwnerAfterRotationKey),
            (TestKeys.Labels.rogueOwner, TestKeys.specRogueOwnerKey),
            (TestKeys.Labels.serverHelper, TestKeys.specHelperKey),
            ("device A approval", TestKeys.specDeviceAApprovalKey),
            ("device A request", TestKeys.specDeviceARequestKey),
            ("device B approval", TestKeys.specDeviceBApprovalKey),
            ("device C approval", TestKeys.specDeviceCApprovalKey),
            (TestKeys.Labels.deviceXApproval, TestKeys.specDeviceXApprovalKey),
            (TestKeys.Labels.rogueHelper, TestKeys.specRogueHelperKey),
        ]
        for (label, printed) in expectations {
            let key = try TestKeys.signingKey(label: label)
            XCTAssertEqual(try key.publicKey.base64url, printed, "public half mismatch for label \(label)")
        }
    }

    /// The reading and notification keys of devices A, B and C use the labels the
    /// spec names; they appear inside the lists, so a wrong derivation would break
    /// every list vector.
    func testReadingAndNotificationKeyLabels() throws {
        let parsed = parsedVectorList(TrustListVectors.v1)
        let deviceA = parsed.body.devices[0]
        let reading = try TestKeys.signingKey(label: TestKeys.Labels.device("A", "reading"))
        let notification = try TestKeys.signingKey(label: TestKeys.Labels.device("A", "notification"))
        XCTAssertEqual(try reading.publicKey.base64url, deviceA.readingKey.base64url)
        XCTAssertEqual(try notification.publicKey.base64url, deviceA.notificationKey.base64url)
    }

    /// `deviceId` is `d-` and the first 24 hex of SHA-256 of the device's approval
    /// key DER (spec section 6).
    func testDeviceIdsMatchTheApprovalKeys() throws {
        let expectations: [(String, String)] = [
            ("device A approval", "d-ae9428d695e414bcefc0ef5b"),
            ("device B approval", "d-629e62343180ad883d8f7a47"),
            ("device C approval", "d-f4e396a67ceefe6a551abbc0"),
        ]
        for (label, expectedDeviceId) in expectations {
            let key = try TestKeys.signingKey(label: label)
            let spki = try key.publicKey
            let digest = Hex.encode(Array(SHA256.hash(data: Data(spki.spkiBytes))))
            XCTAssertEqual("d-" + String(digest.prefix(24)), expectedDeviceId)
        }
    }

    /// `keyId` is the first 16 hex of SHA-256 of the helper key's DER public key.
    func testHelperKeyId() throws {
        let helper = try TestKeys.signingKey(label: TestKeys.Labels.serverHelper)
        XCTAssertEqual(try helper.publicKey.keyIdHex, "38fbd10025f412d0")
    }

    func testSigningAndVerifyingRoundTrip() throws {
        let key = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let data = Array("muster-trust-list/1\n{}".utf8)
        let signature = try key.sign(data)
        let spki = try key.publicKey
        XCTAssertTrue(P256Verifier.verify(signatureBase64url: signature, key: spki, over: data))
        XCTAssertFalse(P256Verifier.verify(signatureBase64url: signature, key: spki, over: Array("x".utf8)))
    }
}
