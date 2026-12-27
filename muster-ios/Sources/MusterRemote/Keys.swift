import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - P-256 public keys as the spec carries them (spec section 2, v5.4)

public enum P256KeyError: Error, Equatable {
    case notBase64URL
    case wrongLength
    case notAnUncompressedP256Point
    case invalidPoint
}

private let p256SPKIPrefix: [UInt8] = {
    let hex = "3059301306072a8648ce3d020106082a8648ce3d030107034200"
    var bytes = [UInt8]()
    bytes.reserveCapacity(hex.count / 2)
    var index = hex.startIndex
    while index < hex.endIndex {
        let next = hex.index(index, offsetBy: 2)
        bytes.append(UInt8(hex[index..<next], radix: 16)!)
        index = next
    }
    return bytes
}()

/// A P-256 public key as the spec carries it: base64url of the 91-byte DER
/// `SubjectPublicKeyInfo` of an uncompressed point (exactly 122 characters), or the
/// 65-byte uncompressed point itself (`04 || X || Y`).
public struct P256PublicKeySPKI: Equatable, Sendable {

    public let spkiBytes: [UInt8]
    public let x963Bytes: [UInt8]

    /// Builds the 91-byte SubjectPublicKeyInfo from a 65-byte uncompressed point.
    public init(x963: [UInt8]) throws {
        guard x963.count == 65, x963[0] == 0x04 else { throw P256KeyError.notAnUncompressedP256Point }
        // Building the CryptoKit key validates that the point is on the curve,
        // as the base64url initializer does, so the accessors below cannot trap.
        guard (try? P256.Signing.PublicKey(x963Representation: Data(x963))) != nil else {
            throw P256KeyError.invalidPoint
        }
        self.x963Bytes = x963
        self.spkiBytes = p256SPKIPrefix + x963
    }

    /// Strictly decodes a key: canonical base64url, exactly the 91-byte uncompressed
    /// form, so a compressed or hybrid point, another curve or a non-canonical
    /// encoding is refused.
    public init(base64url text: String) throws {
        let der: [UInt8]
        do {
            der = try Base64URL.decode(text)
        } catch {
            throw P256KeyError.notBase64URL
        }
        guard der.count == 91 else { throw P256KeyError.wrongLength }
        // The fixed 26-byte prefix, then the 65-byte uncompressed point (04 || X || Y).
        guard Array(der[0..<26]) == p256SPKIPrefix, der[26] == 0x04 else {
            throw P256KeyError.notAnUncompressedP256Point
        }
        // Building the CryptoKit key validates that the point is on the curve.
        let point = Array(der[26..<91])
        guard (try? P256.Signing.PublicKey(x963Representation: Data(point))) != nil else {
            throw P256KeyError.invalidPoint
        }
        self.spkiBytes = der
        self.x963Bytes = point
    }

    public var base64url: String {
        Base64URL.encode(spkiBytes)
    }

    /// SHA-256 of the DER SubjectPublicKeyInfo, 64 lowercase hex characters,
    /// compared in full.
    public var fingerprintHex: String {
        Hex.encode(Array(SHA256.hash(data: Data(spkiBytes))))
    }

    /// The first 16 hex of the fingerprint (`keyId` in a signed answer).
    public var keyIdHex: String {
        String(fingerprintHex.prefix(16))
    }

    var signingPublicKey: P256.Signing.PublicKey {
        // Validated at construction; force-unwrapping is avoided by re-parsing.
        // swiftlint:disable:next force_try
        return try! P256.Signing.PublicKey(x963Representation: Data(x963Bytes))
    }

    var agreementPublicKey: P256.KeyAgreement.PublicKey {
        // swiftlint:disable:next force_try
        return try! P256.KeyAgreement.PublicKey(x963Representation: Data(x963Bytes))
    }
}

// MARK: - DER ECDSA-Sig-Value (spec section 2)

public enum SignatureFormError: Error, Equatable {
    case notBase64URL
    case notDERSequence
    case badInteger
    case negativeInteger
    case nonMinimalEncoding
    case integerOutOfRange
    case trailingBytes
}

/// A DER `ECDSA-Sig-Value` held as its two unsigned integers. Parsing is strict and
/// reconstruction is canonical, so the CryptoKit verifier only ever sees minimal
/// DER; the value of `s` is never lowered, because a high-S signature is accepted.
public struct ECDSASignature: Equatable, Sendable {

    public let r: [UInt8]
    public let s: [UInt8]

    static let curveOrder: [UInt8] = [
        0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00,
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
        0xBC, 0xE6, 0xFA, 0xAD, 0xA7, 0x17, 0x9E, 0x84,
        0xF3, 0xB9, 0xCA, 0xC2, 0xFC, 0x63, 0x25, 0x51,
    ]

    /// Strictly parses DER: a short-form SEQUENCE of two non-negative, minimally
    /// encoded integers, each at least 1 and at most n - 1, with nothing after.
    public static func parse(_ bytes: [UInt8]) throws -> ECDSASignature {
        var position = 0
        guard bytes.count >= 8, bytes[position] == 0x30 else { throw SignatureFormError.notDERSequence }
        position += 1
        let contentLength = Int(bytes[position])
        guard contentLength <= 127, position + contentLength < bytes.count else { throw SignatureFormError.notDERSequence }
        guard position + 1 + contentLength == bytes.count else { throw SignatureFormError.trailingBytes }
        position += 1

        let r = try ECDSASignature.readInteger(bytes, &position)
        let s = try ECDSASignature.readInteger(bytes, &position)
        guard position == bytes.count else { throw SignatureFormError.trailingBytes }
        return ECDSASignature(r: r, s: s)
    }

    /// Reads a base64url signature held only to the section 6 pattern at parse time;
    /// its base64url and DER are judged here.
    public static func parse(base64url text: String) throws -> ECDSASignature {
        let bytes: [UInt8]
        do {
            bytes = try Base64URL.decode(text)
        } catch {
            throw SignatureFormError.notBase64URL
        }
        return try ECDSASignature.parse(bytes)
    }

    private static func readInteger(_ bytes: [UInt8], _ position: inout Int) throws -> [UInt8] {
        guard position < bytes.count, bytes[position] == 0x02 else { throw SignatureFormError.notDERSequence }
        guard position + 1 < bytes.count else { throw SignatureFormError.notDERSequence }
        let length = Int(bytes[position + 1])
        guard length >= 1, length <= 72, position + 2 + length <= bytes.count else { throw SignatureFormError.badInteger }
        var value = Array(bytes[(position + 2)..<(position + 2 + length)])
        position += 2 + length
        // A leading 0x00 is allowed only to keep the value non-negative; without it
        // the first byte's high bit must be clear. Anything else is not minimal DER.
        if value[0] == 0x00 {
            guard value.count >= 2, value[1] & 0x80 != 0 else { throw SignatureFormError.nonMinimalEncoding }
            value.removeFirst()
        } else if value[0] & 0x80 != 0 {
            throw SignatureFormError.negativeInteger
        }
        guard isWithinCurveOrder(value) else { throw SignatureFormError.integerOutOfRange }
        return value
    }

    /// True when 1 <= value <= n - 1 for the P-256 order n.
    static func isWithinCurveOrder(_ value: [UInt8]) -> Bool {
        var significant = value
        while significant.count > 1, significant[0] == 0x00 { significant.removeFirst() }
        guard significant.count <= Self.curveOrder.count else { return false }
        guard significant != Array(repeating: 0x00, count: significant.count) else { return false }
        if significant.count < Self.curveOrder.count {
            return true
        }
        return lexicoCompare(significant, Self.curveOrder) == .orderedAscending
    }

    static func lexicoCompare(_ a: [UInt8], _ b: [UInt8]) -> ComparisonResult {
        if a.count != b.count { return a.count < b.count ? .orderedAscending : .orderedDescending }
        for index in 0..<a.count {
            if a[index] != b[index] {
                return a[index] < b[index] ? .orderedAscending : .orderedDescending
            }
        }
        return .orderedSame
    }

    /// The canonical DER bytes of this signature.
    public var derBytes: [UInt8] {
        let rBody = Self.minimalIntegerBody(r)
        let sBody = Self.minimalIntegerBody(s)
        let content = [UInt8(0x02), UInt8(rBody.count)] + rBody + [UInt8(0x02), UInt8(sBody.count)] + sBody
        return [UInt8(0x30), UInt8(content.count)] + content
    }

    private static func minimalIntegerBody(_ value: [UInt8]) -> [UInt8] {
        var body = value
        while body.count > 1, body[0] == 0x00 { body.removeFirst() }
        if body[0] & 0x80 != 0 { body.insert(0x00, at: 0) }
        return body
    }

    public func ecdsaSignature() throws -> P256.Signing.ECDSASignature {
        try P256.Signing.ECDSASignature(derRepresentation: Data(derBytes))
    }
}

// MARK: - Signing and verifying

/// The message prefixes of spec section 2: the bytes each object is signed over.
public enum MusterMessagePrefix {
    public static let trustList = Array("muster-trust-list/1\n".utf8)
    public static let countersignature = Array("muster-trust-countersign/1\n".utf8)
    public static let reading = Array("muster-reading/1\n".utf8)
    public static let attentionEvent = Array("muster-attention-event/1\n".utf8)
    public static let widgetSummary = Array("muster-widget-summary/1\n".utf8)
    public static let signedPlan = Array("muster-signed-plan/1\n".utf8)
    public static let signedResult = Array("muster-signed-result/1\n".utf8)
    public static let signedRefusal = Array("muster-signed-refusal/1\n".utf8)
    public static let signedAck = Array("muster-signed-ack/1\n".utf8)
}

public enum P256SigningError: Error, Equatable {
    case invalidScalar
    case notBase64URL
    case badSignatureForm
}

/// Alias for P-256 key-agreement private keys across Apple `CryptoKit` and Linux `swift-crypto`.
public typealias P256Agreement = P256.KeyAgreement.PrivateKey

/// An ECDSA P-256 signing key over SHA-256 (spec section 2), built from the raw
/// 32-byte scalar. `rawRepresentation` covers exactly that form on every platform.
public struct P256SigningKey: @unchecked Sendable {

    public let privateKey: P256.Signing.PrivateKey

    public init(rawScalar: [UInt8]) throws {
        guard rawScalar.count == 32 else { throw P256SigningError.invalidScalar }
        guard let key = try? P256.Signing.PrivateKey(rawRepresentation: Data(rawScalar)) else {
            throw P256SigningError.invalidScalar
        }
        self.privateKey = key
    }

    public init() {
        self.privateKey = P256.Signing.PrivateKey()
    }

    public var publicKey: P256PublicKeySPKI {
        get throws {
            try P256PublicKeySPKI(x963: Array(privateKey.publicKey.x963Representation))
        }
    }

    /// Signs data, returning base64url DER. CryptoKit produces a deterministic
    /// signature; whether it is low-S or high-S is the signer's form, and every
    /// verifier accepts either (spec section 6, v5.1).
    public func sign(_ data: [UInt8]) throws -> String {
        let signature = try privateKey.signature(for: Data(data))
        return Base64URL.encode(Array(signature.derRepresentation))
    }
}

public enum P256Verifier {

    /// Verifies an ECDSA signature over P-256 with SHA-256, decoding the signature
    /// strictly first: base64url with no padding and no stray trailing bits, then
    /// strict DER. Any decode failure, a wrong key or a bad point is `false`, which
    /// the call sites turn into their own refusal words (`owner_signature`,
    /// `countersignature`, `bad_signature`). A high-S signature is accepted.
    public static func verify(
        signatureBase64url: String,
        key: P256PublicKeySPKI,
        over data: [UInt8]
    ) -> Bool {
        let parsed: ECDSASignature
        do {
            parsed = try ECDSASignature.parse(base64url: signatureBase64url)
        } catch {
            return false
        }
        let ecdsa: P256.Signing.ECDSASignature
        do {
            ecdsa = try parsed.ecdsaSignature()
        } catch {
            return false
        }
        return key.signingPublicKey.isValidSignature(ecdsa, for: Data(data))
    }
}
