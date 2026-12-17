import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

/// The spec section 16 test keys, derived exactly as the spec says: the P-256 scalar
/// `int(SHA-256("muster test key " + label)) mod (n - 1) + 1`. No key material is
/// stored in the repository; every private key is derived at run time from its label.
enum TestKeys {

    /// The P-256 order n, minus one.
    private static let orderMinusOne: [UInt8] = [
        0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00,
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
        0xBC, 0xE6, 0xFA, 0xAD, 0xA7, 0x17, 0x9E, 0x84,
        0xF3, 0xB9, 0xCA, 0xC2, 0xFC, 0x63, 0x25, 0x50,
    ]

    static func scalar(fromLabel label: String) -> [UInt8] {
        let digest = SHA256.hash(data: Data(("muster test key " + label).utf8))
        var value = Array(digest)
        // value < 2^256 and 2 * (n - 1) > 2^256, so one conditional subtraction is
        // exactly the modulo.
        if ECDSASignature.lexicoCompare(value, orderMinusOne) != .orderedAscending {
            value = Self.subtract(value, orderMinusOne)
        }
        value = Self.increment(value)
        return value
    }

    static func signingKey(label: String) throws -> P256SigningKey {
        try P256SigningKey(rawScalar: scalar(fromLabel: label))
    }

    static func agreementKey(rawHex: String) throws -> P256.KeyAgreement.PrivateKey {
        try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(Hex.decodeLowercase(rawHex)!))
    }

    static func signingKey(rawHex: String) throws -> P256SigningKey {
        try P256SigningKey(rawScalar: Hex.decodeLowercase(rawHex)!)
    }

    static func compare(_ a: [UInt8], _ b: [UInt8]) -> ComparisonResult {
        ECDSASignature.lexicoCompare(a, b)
    }

    /// The P-256 order n.
    static let curveOrder: [UInt8] = [
        0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00,
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
        0xBC, 0xE6, 0xFA, 0xAD, 0xA7, 0x17, 0x9E, 0x84,
        0xF3, 0xB9, 0xCA, 0xC2, 0xFC, 0x63, 0x25, 0x51,
    ]

    /// n - s, the other form of the same ECDSA signature (high S).
    static func complementToOrder(_ s: [UInt8]) -> [UInt8] {
        subtract(curveOrder, s)
    }

    static func subtract(_ a: [UInt8], _ b: [UInt8]) -> [UInt8] {
        var b = b
        if b.count < a.count { b = Array(repeating: 0, count: a.count - b.count) + b }
        var out = a
        var borrow = 0
        for index in stride(from: out.count - 1, through: 0, by: -1) {
            let difference = Int(out[index]) - Int(b[index]) - borrow
            if difference < 0 {
                out[index] = UInt8(difference + 256)
                borrow = 1
            } else {
                out[index] = UInt8(difference)
                borrow = 0
            }
        }
        return out
    }

    static func increment(_ a: [UInt8]) -> [UInt8] {
        var out = a
        for index in stride(from: out.count - 1, through: 0, by: -1) {
            let incremented = out[index] &+ 1
            out[index] = incremented
            if incremented != 0 { break }
        }
        return out
    }

    // MARK: The spec's key labels

    enum Labels {
        static let owner = "owner"
        static let ownerAfterRotation = "owner after rotation (T24 only)"
        static let rogueOwner = "rogue owner (not pinned)"
        static let serverHelper = "server helper"
        static let deviceXApproval = "device X approval (not on any list)"
        static let rogueHelper = "rogue helper (not enrolled)"

        static func device(_ letter: String, _ role: String) -> String {
            "device \(letter) \(role)"
        }
    }

    // MARK: Fingerprints printed in the spec

    static let expectedFingerprints: [String: String] = [
        Labels.owner: "2d0ad701cd9712e62fc00c4008b81f442427a5b1c565b5481c9770d51e88aef2",
        Labels.ownerAfterRotation: "f57d7b3aed19d1cf752b3a29f5232a34e7a0fa9fc8b5f0c82059909acdbddc3d",
        Labels.rogueOwner: "40ed8ebe86c09c002acbd2d2a44cceba08eef9d84c30f5a88883ab92c2141d95",
        Labels.serverHelper: "38fbd10025f412d013b617d0fcb5c48b602560e7ffd5b14eac66aa43a42d0f07",
        "device A approval": "ae9428d695e414bcefc0ef5b14b21a69ba2749a3a39b628d5583c5c744721a68",
        "device A request": "798323228ddf18cd2b50db290c964e6975f70677d1f524b1d772560fe5d83739",
        "device B approval": "629e62343180ad883d8f7a47bd2a2a153f952eaca1280c3d55dac6595260549a",
        "device C approval": "f4e396a67ceefe6a551abbc0425245758b4f9c81e8ec8814f9d68ea3ff1605f4",
        Labels.deviceXApproval: "3777a9e7425367705d2e9b4f23256e85ebdb31b3de5db90dca817bd3b28937cd",
        Labels.rogueHelper: "34be960470e0e4e5753aaa1166d73b8aef20b05ab453746754d52a054fb5660c",
    ]

    // MARK: Public keys printed in the spec

    static let specOwnerKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw"
    static let specOwnerAfterRotationKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEupDAVWZ7zS6qwoDX4eW_6TvQjFea1VKKb5WgUXz_nASY71O6DavTImTpgwYibD3eVn_C_mgjpEsYh6Do7Crpsw"
    static let specRogueOwnerKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEBeBfmdTfUbAQUH7Kn-LAXnK7MimR4Lg0OOCy8BI6RXyduxyJtlDpjqGgL6nSMQBY5bwmQsZ1g6QuSCxhz4I1aQ"
    static let specHelperKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg"
    static let specDeviceAApprovalKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg"
    static let specDeviceARequestKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
    static let specDeviceBApprovalKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg"
    static let specDeviceCApprovalKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETH7k5HURk_7DG-eMy6GVf66aD_dyBNIDRLa3uTE8mP92HxEXdfjyCUxsXHR34I0zbGhv7AWgXnX6fPjnCPKg6w"
    static let specDeviceXApprovalKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7LCZF3FUIllAX5hkuQv0rHU7bl5AuQLJ5Pmd21vcQkK-_kfyZdqKoMeXhkaAzD2uOTeu7NLy9X-vzi6Nt6RZIw"
    static let specRogueHelperKey = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAESUQZoy7P6Eua62UCeJvTZF7LzCX2Jb4L9NN_raKYT6_yDrRqx-ud2pf-Ogw66b1Dsj8-Hfcb82GN-8sUCuqhHw"
}

/// Parses one of the spec's JSON blocks with the strict parser and rebuilds the
/// typed vector object from it.
func parsedVectorList(_ json: String, file: StaticString = #filePath, line: UInt = #line) -> SignedTrustList {
    do {
        let value = try CanonicalParser.parse(Array(json.utf8))
        return try SignedTrustList.parse(value)
    } catch {
        XCTFail("vector list failed to parse: \(error)", file: file, line: line)
        preconditionFailure()
    }
}

