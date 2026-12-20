import Foundation
import MusterRemote

/// Why a scanned or pasted line is not a pairing code.  Every case is a refusal: nothing
/// is paired, nothing is stored and nothing is contacted, whatever the input was.
public enum PairingPayloadError: Error, Equatable, Sendable {
    /// Nothing was scanned or pasted.
    case empty
    /// The input is longer than a pairing code can be.
    case tooLarge
    /// The input is a link or another URI shape, not a Muster pairing code.
    case wrongScheme
    /// The input is a pairing document of another contract or version.
    case wrongVersion
    /// The input is not a pairing document at all.
    case unreadable
    /// The hub address is not https.
    case insecureHubURL
    /// The owner key is not a P-256 SubjectPublicKeyInfo Muster can read.
    case badOwnerKey
    /// The owner fingerprint is not 64 lowercase hexadecimal characters.
    case badOwnerFingerprint
    /// The owner fingerprint does not match the key the code carries.
    case fingerprintMismatch
    /// The pairing token is outside the shape Muster writes.
    case badPairingToken

    init(_ error: PairingError) {
        switch error {
        case .payloadTooLarge: self = .tooLarge
        case .badFormat: self = .unreadable
        case .badContract: self = .wrongVersion
        case .insecureHubURL: self = .insecureHubURL
        case .badOwnerKey: self = .badOwnerKey
        case .badOwnerFingerprint: self = .badOwnerFingerprint
        case .ownerFingerprintMismatch: self = .fingerprintMismatch
        case .badPairingToken: self = .badPairingToken
        case .badFingerprint: self = .badOwnerFingerprint
        }
    }
}

/// The pairing code the Mac shows, read for the phone's pairing screen.
///
/// MusterRemote defines this payload: `PairingCode`, contract `muster-pair/1`, one
/// canonical object with exactly `contract`, `hubURL`, `ownerKey`, `ownerKeyFingerprint`
/// and `pairingToken`.  A QR code and a pasted line carry that document as text, so this
/// type accepts exactly the document MusterRemote parses and refuses everything else: a
/// link or any other URI shape, another contract or version, a document with a missing
/// or unknown key, an oversized input, a hub address that is not https, an owner key
/// that is not a P-256 SubjectPublicKeyInfo, a fingerprint that is not 64 lowercase hex
/// characters, a fingerprint that does not match the key it names, and a pairing token
/// outside the shape MusterRemote accepts.
///
/// Reading a code is local: it contacts no hub, keeps no token and pairs nothing.
public struct PairingPayload: Equatable, Sendable {

    public static let contract = PairingCode.contract
    public static let maximumBytes = PairingCode.maxBytes

    public let hubURL: URL
    public let ownerKeyBase64URL: String
    /// SHA-256 of the owner key's SubjectPublicKeyInfo, 64 lowercase hex characters,
    /// already checked against the key the code carries.
    public let ownerKeyFingerprint: String
    public let pairingToken: String
    /// The full fingerprint in sixteen four-character uppercase groups across two lines,
    /// never truncated, for the side-by-side comparison with the Mac.
    public let comparisonFingerprint: String

    private init(
        hubURL: URL,
        ownerKeyBase64URL: String,
        ownerKeyFingerprint: String,
        pairingToken: String,
        comparisonFingerprint: String
    ) {
        self.hubURL = hubURL
        self.ownerKeyBase64URL = ownerKeyBase64URL
        self.ownerKeyFingerprint = ownerKeyFingerprint
        self.pairingToken = pairingToken
        self.comparisonFingerprint = comparisonFingerprint
    }

    /// Reads a scanned or pasted line.  Surrounding whitespace and newlines are dropped
    /// before the document is judged; nothing else about the text is changed.
    public static func parse(text: String) throws -> PairingPayload {
        try parse(bytes: Array(text.trimmingCharacters(in: .whitespacesAndNewlines).utf8))
    }

    public static func parse(data: Data) throws -> PairingPayload {
        try parse(bytes: Array(data))
    }

    public static func parse(bytes: [UInt8]) throws -> PairingPayload {
        guard !bytes.isEmpty else { throw PairingPayloadError.empty }
        guard bytes.count <= maximumBytes else { throw PairingPayloadError.tooLarge }
        // A pairing code is one canonical object.  Anything else is refused before the
        // strict parser runs, so a link reads as a link and a word reads as a word.
        guard firstMeaningfulByte(bytes) == UInt8(ascii: "{") else {
            throw looksLikeURI(bytes) ? PairingPayloadError.wrongScheme : PairingPayloadError.unreadable
        }
        let code: PairingCode
        do {
            code = try PairingCode.parse(bytes)
        } catch let error as PairingError {
            throw PairingPayloadError(error)
        } catch {
            throw PairingPayloadError.unreadable
        }
        let formatted: String
        do {
            formatted = try DeviceKeyBundle.formatFingerprintForComparison(code.ownerKeyFingerprint)
        } catch {
            throw PairingPayloadError.badOwnerFingerprint
        }
        return PairingPayload(
            hubURL: code.hubURL,
            ownerKeyBase64URL: code.ownerKey.base64url,
            ownerKeyFingerprint: code.ownerKeyFingerprint,
            pairingToken: code.pairingToken,
            comparisonFingerprint: formatted
        )
    }

    private static func firstMeaningfulByte(_ bytes: [UInt8]) -> UInt8? {
        bytes.first { $0 != 0x20 && $0 != 0x09 && $0 != 0x0A && $0 != 0x0D }
    }

    /// True for an RFC 3986 scheme followed by a colon, which no pairing document has.
    private static func looksLikeURI(_ bytes: [UInt8]) -> Bool {
        let text = String(decoding: bytes, as: UTF8.self)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard let colon = text.firstIndex(of: ":"), colon != text.startIndex else { return false }
        let scheme = text[text.startIndex..<colon]
        guard let first = scheme.first, first.isASCII, first.isLetter else { return false }
        return scheme.allSatisfy {
            $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "+" || $0 == "-" || $0 == ".")
        }
    }
}
