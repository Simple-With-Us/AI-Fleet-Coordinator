import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - The owner key pin and history (spec section 10)

public enum OwnerTrustFileError: Error, Equatable {
    case pinTooLarge
    case pinMissingNewline
    case pinNotOneKey
    case badHistoryLine
    case historyNotContiguous
    case historyNotExactlyOneOpenEntry
    case openEntryKeyDiffersFromPin
    case badReopenLine
}

/// `/etc/muster/owner.pub`: one line, base64url DER `SubjectPublicKeyInfo` of the
/// current owner key, then a line feed, at most 1,024 bytes.
public struct OwnerPin: Equatable, Sendable {

    public static let maximumBytes = 1_024

    public let ownerKey: P256PublicKeySPKI

    public init(ownerKey: P256PublicKeySPKI) {
        self.ownerKey = ownerKey
    }

    public static func parse(_ fileBytes: [UInt8]) throws -> OwnerPin {
        guard fileBytes.count <= maximumBytes else { throw OwnerTrustFileError.pinTooLarge }
        guard fileBytes.count >= 2, fileBytes.last == UInt8(ascii: "\n") else {
            throw OwnerTrustFileError.pinMissingNewline
        }
        let line = String(decoding: fileBytes[..<(fileBytes.count - 1)], as: UTF8.self)
        guard let key = try? P256PublicKeySPKI(base64url: line) else {
            throw OwnerTrustFileError.pinNotOneKey
        }
        return OwnerPin(ownerKey: key)
    }

    public var fileBytes: [UInt8] {
        Array(ownerKey.base64url.utf8) + [UInt8(ascii: "\n")]
    }
}

/// One line of `/etc/muster/owner-history.jsonl`:
/// `{"fromVersion","ownerKey","toSHA256","toVersion"}`, canonical JSON; `toVersion`
/// and `toSHA256` are `null` for the current key.
public struct OwnerHistoryLine: Equatable, Sendable {

    public let fromVersion: Int64
    public let ownerKey: P256PublicKeySPKI
    public let toSHA256: String?
    public let toVersion: Int64?

    public init(
        fromVersion: Int64,
        ownerKey: P256PublicKeySPKI,
        toSHA256: String?,
        toVersion: Int64?
    ) throws {
        // muster_trust_files.py bounds every version by MAX_VERSION (2^53 - 1), so
        // the phone must too: a line above it is refused there and would overflow
        // the contiguity arithmetic in `OwnerHistory.init`.
        guard fromVersion >= 1, fromVersion <= canonicalMaximumInteger else {
            throw OwnerTrustFileError.badHistoryLine
        }
        if (toSHA256 == nil) != (toVersion == nil) {
            throw OwnerTrustFileError.badHistoryLine
        }
        if let hash = toSHA256, !TrustListBody.isSixtyFourLowercaseHex(hash) {
            throw OwnerTrustFileError.badHistoryLine
        }
        guard toVersion == nil || (toVersion! >= 1 && toVersion! <= canonicalMaximumInteger) else {
            throw OwnerTrustFileError.badHistoryLine
        }
        if let to = toVersion, to < fromVersion {
            // muster_trust_files.py refuses an inverted range, so the phone must too.
            throw OwnerTrustFileError.badHistoryLine
        }
        self.fromVersion = fromVersion
        self.ownerKey = ownerKey
        self.toSHA256 = toSHA256
        self.toVersion = toVersion
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "fromVersion", value: .int(fromVersion)),
            .init(key: "ownerKey", value: .string(ownerKey.base64url)),
            .init(key: "toSHA256", value: toSHA256.map { .string($0) } ?? .null),
            .init(key: "toVersion", value: toVersion.map { .int($0) } ?? .null),
        ])
    }

    public static func parse(_ value: CanonicalValue) throws -> OwnerHistoryLine {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys(["fromVersion", "ownerKey", "toSHA256", "toVersion"])
                .map { ($0.key, $0.value) }
        )
        let fromVersion = try members["fromVersion"]!.requireInt()
        let ownerKeyText = try members["ownerKey"]!.requireString()
        guard let ownerKey = try? P256PublicKeySPKI(base64url: ownerKeyText) else {
            throw OwnerTrustFileError.badHistoryLine
        }
        let toSHA256: String?
        if members["toSHA256"]!.isNull() {
            toSHA256 = nil
        } else {
            let text = try members["toSHA256"]!.requireString()
            guard TrustListBody.isSixtyFourLowercaseHex(text) else { throw OwnerTrustFileError.badHistoryLine }
            toSHA256 = text
        }
        let toVersion: Int64?
        if members["toVersion"]!.isNull() {
            toVersion = nil
        } else {
            toVersion = try members["toVersion"]!.requireInt()
        }
        return try OwnerHistoryLine(
            fromVersion: fromVersion,
            ownerKey: ownerKey,
            toSHA256: toSHA256,
            toVersion: toVersion
        )
    }
}

/// The owner history the pin's module returns: one canonical JSON line per owner
/// key, contiguous from version 1, with exactly one open entry whose key is the pin
/// (spec section 10).
public struct OwnerHistory: Equatable, Sendable {

    public let lines: [OwnerHistoryLine]

    public init(lines: [OwnerHistoryLine]) throws {
        guard !lines.isEmpty else { throw OwnerTrustFileError.historyNotContiguous }
        guard lines[0].fromVersion == 1 else { throw OwnerTrustFileError.historyNotContiguous }
        for index in 1..<lines.count {
            guard let previousTo = lines[index - 1].toVersion else {
                throw OwnerTrustFileError.historyNotExactlyOneOpenEntry
            }
            guard lines[index].fromVersion == previousTo + 1 else { throw OwnerTrustFileError.historyNotContiguous }
        }
        let openLines = lines.filter { $0.toVersion == nil }
        guard openLines.count == 1, openLines[0].fromVersion == (lines.last?.fromVersion ?? 0) else {
            throw OwnerTrustFileError.historyNotExactlyOneOpenEntry
        }
        self.lines = lines
    }

    /// Parses one line per record line, refusing a line that is not canonical JSON
    /// with exactly those four keys and patterns.  Each parsed line is re-encoded and
    /// compared byte for byte, so the phone accepts exactly the lines the helper's
    /// canonical writer produces and nothing else.
    public static func parse(jsonLines lines: [[UInt8]]) throws -> OwnerHistory {
        let parsed = try lines.map { line -> OwnerHistoryLine in
            let value = try CanonicalParser.parse(line)
            let parsed = try OwnerHistoryLine.parse(value)
            let reencoded = try parsed.toCanonicalValue().canonicalBytes()
            guard reencoded == line else { throw OwnerTrustFileError.badHistoryLine }
            return parsed
        }
        return try OwnerHistory(lines: parsed)
    }

    public func validate(against pin: OwnerPin) throws {
        guard let open = lines.last, open.toVersion == nil else {
            throw OwnerTrustFileError.historyNotExactlyOneOpenEntry
        }
        guard open.ownerKey == pin.ownerKey else {
            throw OwnerTrustFileError.openEntryKeyDiffersFromPin
        }
    }

    /// The key the history assigns to a version: the line whose range covers it.
    public func assignedKey(forVersion version: Int64) -> P256PublicKeySPKI? {
        for line in lines {
            let covers = line.fromVersion <= version && (line.toVersion == nil || version <= line.toVersion!)
            if covers { return line.ownerKey }
        }
        return nil
    }

    /// The body hash the history pins for a version (`toSHA256` of the line whose
    /// `toVersion` names it), when one exists.
    public func toSHA256(forVersion version: Int64) -> String? {
        lines.first(where: { $0.toVersion == version })?.toSHA256
    }
}

// MARK: - The reopen code check group (spec section 9, proposal; vectors printed)

/// The display of a reopen code (spec section 9). The whole reopen record and rule C
/// are OPEN; the check group is the printed form the owner compares, and the frozen
/// verifier refuses every rule C entry `reopen_unavailable` before reaching it.
public enum ReopenCode {

    /// The first 4 hex of SHA-256 of `muster-reopen-check/1\n<version>\n<deviceId>\n<code>`.
    public static func checkGroup(version: Int64, deviceId: String, code: String) -> String {
        let payload =
            "muster-reopen-check/1\n\(version)\n\(deviceId)\n\(code)"
        let digest = SHA256.hash(data: Data(payload.utf8))
        return String(Hex.encode(Array(digest)).prefix(4))
    }

    /// The code in eight groups of four and a check group.
    public static func display(version: Int64, deviceId: String, code: String) -> String {
        var groups = [String]()
        var index = code.startIndex
        while index < code.endIndex, groups.count < 8 {
            let next = code.index(index, offsetBy: 4, limitedBy: code.endIndex) ?? code.endIndex
            groups.append(String(code[index..<next]))
            index = next
        }
        return groups.joined(separator: "-") + " " + checkGroup(version: version, deviceId: deviceId, code: code)
    }
}
