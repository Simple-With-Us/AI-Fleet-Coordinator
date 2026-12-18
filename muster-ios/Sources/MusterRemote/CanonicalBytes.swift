import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - Canonical values (spec section 2)

/// One JSON value as the spec's canonical bytes define them: objects, arrays,
/// strings, integers, `true`, `false` and `null`, and nothing else. The type keeps
/// booleans apart from numbers, so a boolean where a number belongs (or the
/// reverse) is refused by every typed reader.
public enum CanonicalValue: Equatable, Sendable {
    case null
    case bool(Bool)
    case int(Int64)
    case string(String)
    case array([CanonicalValue])
    case object([CanonicalMember])
}

public struct CanonicalMember: Equatable, Sendable {
    public let key: String
    public let value: CanonicalValue

    public init(key: String, value: CanonicalValue) {
        self.key = key
        self.value = value
    }
}

public enum CanonicalError: Error, Equatable {
    case notPrintableASCII
    case integerOutOfRange
    case duplicateKey(String)
}

/// The spec's integer bound: magnitude at most 2^53 - 1.
public let canonicalMaximumInteger: Int64 = 9_007_199_254_740_991

private extension CanonicalValue {

    /// Appends one canonical member written by this encoder itself, never by
    /// JSONEncoder or `.sortedKeys`, whose key order is not a byte sort.
    func writeCanonical(into out: inout [UInt8]) throws {
        switch self {
        case .null:
            out.append(contentsOf: Array("null".utf8))
        case .bool(true):
            out.append(contentsOf: Array("true".utf8))
        case .bool(false):
            out.append(contentsOf: Array("false".utf8))
        case .int(let value):
            guard value >= -canonicalMaximumInteger, value <= canonicalMaximumInteger else { throw CanonicalError.integerOutOfRange }
            out.append(contentsOf: Array(String(value).utf8))
        case .string(let value):
            try CanonicalValue.writeCanonicalString(value, into: &out)
        case .array(let values):
            out.append(UInt8(ascii: "["))
            for (index, value) in values.enumerated() {
                if index > 0 { out.append(UInt8(ascii: ",")) }
                try value.writeCanonical(into: &out)
            }
            out.append(UInt8(ascii: "]"))
        case .object(let members):
            out.append(UInt8(ascii: "{"))
            let sorted = try CanonicalValue.sortedMembers(members)
            for (index, member) in sorted.enumerated() {
                if index > 0 { out.append(UInt8(ascii: ",")) }
                try CanonicalValue.writeCanonicalString(member.key, into: &out)
                out.append(UInt8(ascii: ":"))
                try member.value.writeCanonical(into: &out)
            }
            out.append(UInt8(ascii: "}"))
        }
    }

    /// Object members sorted by key, comparing keys as byte strings, so `B` sorts
    /// before `a` and `a10` before `a9`. Duplicate keys are refused; a member whose
    /// value is `null` is written, never left out.
    static func sortedMembers(_ members: [CanonicalMember]) throws -> [CanonicalMember] {
        let sorted = members.sorted {
            Array($0.key.utf8).lexicographicallyPrecedes(Array($1.key.utf8))
        }
        for index in 1..<sorted.count where sorted[index - 1].key == sorted[index].key {
            throw CanonicalError.duplicateKey(sorted[index].key)
        }
        return sorted
    }

    static func writeCanonicalString(_ value: String, into out: inout [UInt8]) throws {
        out.append(UInt8(ascii: "\""))
        for byte in value.utf8 {
            switch byte {
            case UInt8(ascii: "\""):
                out.append(UInt8(ascii: "\\"))
                out.append(UInt8(ascii: "\""))
            case UInt8(ascii: "\\"):
                out.append(UInt8(ascii: "\\"))
                out.append(UInt8(ascii: "\\"))
            case 0x20...0x7E:
                out.append(byte)
            default:
                throw CanonicalError.notPrintableASCII
            }
        }
        out.append(UInt8(ascii: "\""))
    }
}

extension CanonicalValue {

    /// The canonical bytes of this value (spec section 2). Throws on any string
    /// outside printable ASCII and on any integer past 2^53 - 1.
    public func canonicalBytes() throws -> [UInt8] {
        var out = [UInt8]()
        try writeCanonical(into: &out)
        return out
    }

    public func canonicalData() throws -> Data {
        Data(try canonicalBytes())
    }

    /// SHA-256 of the canonical bytes, lowercase hex.
    public func canonicalSHA256Hex() throws -> String {
        Hex.encode(Array(SHA256.hash(data: Data(try canonicalBytes()))))
    }
}

// MARK: - The strict parser (spec section 2, v5.2)

public enum StrictParseError: Error, Equatable {
    case trailingContent
    case syntaxError
    case duplicateKey(String)
    case invalidEscape
    case notPrintableASCII
    case floatingPointNumber
    case leadingZero
    case negativeZero
    case integerOutOfRange
    case tooDeep
    case inputTooLarge
    case tooManyElements
}

/// The strict parser every signed or hashed object is read with: it refuses
/// duplicate keys, floating-point numbers, any string that is not printable ASCII,
/// and keeps `true` and `false` apart from numbers. Formatting and key order of the
/// input do not matter; canonical bytes are computed by the encoder wherever a hash
/// or signature needs them.
public enum CanonicalParser {

    /// Maximum nesting the parser follows, so a hostile document cannot exhaust the
    /// stack. Chosen to fail closed; every object the spec's shapes build nests far
    /// less.
    public static let maximumDepth = 64

    /// Maximum raw bytes one document may carry, checked before any entry point
    /// copies its input into a byte array, so an oversized network- or
    /// tool-boundary input cannot exhaust memory before parsing even starts.
    /// Every document the spec's shapes build is far smaller.
    public static let maximumBytes = 1_048_576

    /// Maximum values one document may hold, containers and scalars alike,
    /// counted as parsing goes, so a byte-bounded document packed with small
    /// values cannot drive allocation and parse time past what its size
    /// suggests. Every document the spec's shapes build is far smaller.
    public static let maximumElements = 65_536

    public static func parse(_ data: Data) throws -> CanonicalValue {
        guard data.count <= maximumBytes else { throw StrictParseError.inputTooLarge }
        return try parse(Array(data))
    }

    public static func parse(_ text: String) throws -> CanonicalValue {
        guard text.utf8.count <= maximumBytes else { throw StrictParseError.inputTooLarge }
        return try parse(Array(text.utf8))
    }

    public static func parse(_ bytes: [UInt8]) throws -> CanonicalValue {
        guard bytes.count <= maximumBytes else { throw StrictParseError.inputTooLarge }
        var parser = Parser(bytes: bytes)
        let value = try parser.parseValue(depth: 0)
        parser.skipWhitespace()
        guard parser.isAtEnd else { throw StrictParseError.trailingContent }
        return value
    }

    private struct Parser {
        let bytes: [UInt8]
        var position = 0
        var elementCount = 0

        var isAtEnd: Bool { position >= bytes.count }

        mutating func skipWhitespace() {
            while position < bytes.count {
                switch bytes[position] {
                case 0x20, 0x09, 0x0A, 0x0D:
                    position += 1
                default:
                    return
                }
            }
        }

        mutating func parseValue(depth: Int) throws -> CanonicalValue {
            guard depth <= CanonicalParser.maximumDepth else { throw StrictParseError.tooDeep }
            elementCount += 1
            guard elementCount <= CanonicalParser.maximumElements else {
                throw StrictParseError.tooManyElements
            }
            skipWhitespace()
            guard !isAtEnd else { throw StrictParseError.syntaxError }
            switch bytes[position] {
            case UInt8(ascii: "{"): return try parseObject(depth: depth)
            case UInt8(ascii: "["): return try parseArray(depth: depth)
            case UInt8(ascii: "\""): return .string(try parseString())
            case UInt8(ascii: "t"): try expectLiteral("true"); return .bool(true)
            case UInt8(ascii: "f"): try expectLiteral("false"); return .bool(false)
            case UInt8(ascii: "n"): try expectLiteral("null"); return .null
            case UInt8(ascii: "-"), UInt8(ascii: "0")...UInt8(ascii: "9"):
                return try parseNumber()
            default:
                throw StrictParseError.syntaxError
            }
        }

        mutating func expectLiteral(_ literal: String) throws {
            let literalBytes = Array(literal.utf8)
            guard position + literalBytes.count <= bytes.count,
                  Array(bytes[position..<(position + literalBytes.count)]) == literalBytes else {
                throw StrictParseError.syntaxError
            }
            position += literalBytes.count
        }

        mutating func parseObject(depth: Int) throws -> CanonicalValue {
            position += 1 // opening brace
            var members = [CanonicalMember]()
            var seenKeys = Set<String>()
            skipWhitespace()
            if !isAtEnd, bytes[position] == UInt8(ascii: "}") {
                position += 1
                return .object(members)
            }
            while true {
                skipWhitespace()
                guard !isAtEnd, bytes[position] == UInt8(ascii: "\"") else { throw StrictParseError.syntaxError }
                let key = try parseString()
                skipWhitespace()
                guard !isAtEnd, bytes[position] == UInt8(ascii: ":") else { throw StrictParseError.syntaxError }
                position += 1
                let value = try parseValue(depth: depth + 1)
                guard seenKeys.insert(key).inserted else {
                    throw StrictParseError.duplicateKey(key)
                }
                members.append(CanonicalMember(key: key, value: value))
                skipWhitespace()
                guard !isAtEnd else { throw StrictParseError.syntaxError }
                switch bytes[position] {
                case UInt8(ascii: ","):
                    position += 1
                case UInt8(ascii: "}"):
                    position += 1
                    return .object(members)
                default:
                    throw StrictParseError.syntaxError
                }
            }
        }

        mutating func parseArray(depth: Int) throws -> CanonicalValue {
            position += 1 // opening bracket
            var values = [CanonicalValue]()
            skipWhitespace()
            if !isAtEnd, bytes[position] == UInt8(ascii: "]") {
                position += 1
                return .array(values)
            }
            while true {
                let value = try parseValue(depth: depth + 1)
                values.append(value)
                skipWhitespace()
                guard !isAtEnd else { throw StrictParseError.syntaxError }
                switch bytes[position] {
                case UInt8(ascii: ","):
                    position += 1
                case UInt8(ascii: "]"):
                    position += 1
                    return .array(values)
                default:
                    throw StrictParseError.syntaxError
                }
            }
        }

        mutating func parseString() throws -> String {
            position += 1 // opening quote
            var out = [UInt8]()
            while true {
                guard position < bytes.count else { throw StrictParseError.syntaxError }
                let byte = bytes[position]
                switch byte {
                case UInt8(ascii: "\""):
                    position += 1
                    return String(decoding: out, as: UTF8.self)
                case UInt8(ascii: "\\"):
                    guard position + 1 < bytes.count else { throw StrictParseError.syntaxError }
                    let escape = bytes[position + 1]
                    // Only the two escapes the canonical encoder writes are read;
                    // nothing else (`\n`, `\u`, `\/`, ...) is accepted.
                    switch escape {
                    case UInt8(ascii: "\""):
                        out.append(UInt8(ascii: "\""))
                    case UInt8(ascii: "\\"):
                        out.append(UInt8(ascii: "\\"))
                    default:
                        throw StrictParseError.invalidEscape
                    }
                    position += 2
                case 0x20...0x7E:
                    out.append(byte)
                    position += 1
                default:
                    throw StrictParseError.notPrintableASCII
                }
            }
        }

        mutating func parseNumber() throws -> CanonicalValue {
            var start = position
            var negative = false
            if bytes[position] == UInt8(ascii: "-") {
                negative = true
                position += 1
            }
            guard position < bytes.count else { throw StrictParseError.syntaxError }
            switch bytes[position] {
            case UInt8(ascii: "0"):
                position += 1
                if position < bytes.count, bytes[position] >= UInt8(ascii: "0"), bytes[position] <= UInt8(ascii: "9") {
                    throw StrictParseError.leadingZero
                }
            case UInt8(ascii: "1")...UInt8(ascii: "9"):
                while position < bytes.count, bytes[position] >= UInt8(ascii: "0"), bytes[position] <= UInt8(ascii: "9") {
                    position += 1
                }
            default:
                throw StrictParseError.syntaxError
            }
            if position < bytes.count, bytes[position] == UInt8(ascii: ".") {
                throw StrictParseError.floatingPointNumber
            }
            if position < bytes.count, bytes[position] == UInt8(ascii: "e") || bytes[position] == UInt8(ascii: "E") {
                throw StrictParseError.floatingPointNumber
            }
            let digitBytes = Array(bytes[(negative ? start + 1 : start)..<position])
            start = position
            guard let magnitude = Int64(String(decoding: digitBytes, as: UTF8.self)) else {
                throw StrictParseError.integerOutOfRange
            }
            guard magnitude <= canonicalMaximumInteger else { throw StrictParseError.integerOutOfRange }
            if negative {
                // `-0` is refused: it is not the integer the canonical encoder writes.
                if magnitude == 0 { throw StrictParseError.negativeZero }
                return .int(-magnitude)
            }
            return .int(magnitude)
        }
    }
}

// MARK: - Typed readers

extension CanonicalValue {

    public func member(named key: String) -> CanonicalValue? {
        guard case .object(let members) = self else { return nil }
        return members.first(where: { $0.key == key })?.value
    }

    public func requireObject() throws -> [CanonicalMember] {
        guard case .object(let members) = self else { throw StrictParseError.syntaxError }
        return members
    }

    public func requireArray() throws -> [CanonicalValue] {
        guard case .array(let values) = self else { throw StrictParseError.syntaxError }
        return values
    }

    public func requireString() throws -> String {
        guard case .string(let value) = self else { throw StrictParseError.syntaxError }
        return value
    }

    /// Reads an integer, refusing a boolean where a number belongs (and the reverse,
    /// which the value type already keeps apart).
    public func requireInt() throws -> Int64 {
        guard case .int(let value) = self else { throw StrictParseError.syntaxError }
        return value
    }

    public func requireBool() throws -> Bool {
        guard case .bool(let value) = self else { throw StrictParseError.syntaxError }
        return value
    }

    public func isNull() -> Bool {
        if case .null = self { return true }
        return false
    }

    /// Requires exactly the named keys, refusing duplicates (the parser already
    /// refuses them) and every unknown key.
    public func objectWithExactKeys(_ keys: Set<String>) throws -> [CanonicalMember] {
        let members = try requireObject()
        let present = members.map(\.key)
        guard Set(present).count == present.count else { throw StrictParseError.syntaxError }
        for key in present {
            guard keys.contains(key) else { throw StrictParseError.syntaxError }
        }
        guard present.count == keys.count else { throw StrictParseError.syntaxError }
        return members
    }
}
