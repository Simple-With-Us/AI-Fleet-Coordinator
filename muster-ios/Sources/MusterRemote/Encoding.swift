import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - Base64url (RFC 4648 section 5, canonical, no padding)

/// Canonical base64url per spec section 2 and section 5 (v5.4): only the RFC 4648
/// section 5 alphabet, no `=` padding, a length a whole number of bytes can have, and
/// no stray trailing bits, so re-encoding the decoded bytes gives back the same text.
public enum Base64URL {

    public enum DecodeError: Error, Equatable {
        case characterOutsideAlphabet
        case impossibleLength
        case strayTrailingBits
    }

    private static let encodeTable: [UInt8] = Array(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_".utf8
    )

    public static func encode(_ bytes: [UInt8]) -> String {
        var out = [UInt8]()
        out.reserveCapacity((bytes.count + 2) / 3 * 4)
        var index = 0
        while index + 3 <= bytes.count {
            let n = UInt32(bytes[index]) << 16 | UInt32(bytes[index + 1]) << 8 | UInt32(bytes[index + 2])
            out.append(encodeTable[Int((n >> 18) & 63)])
            out.append(encodeTable[Int((n >> 12) & 63)])
            out.append(encodeTable[Int((n >> 6) & 63)])
            out.append(encodeTable[Int(n & 63)])
            index += 3
        }
        let rest = bytes.count - index
        if rest == 1 {
            let n = UInt32(bytes[index]) << 16
            out.append(encodeTable[Int((n >> 18) & 63)])
            out.append(encodeTable[Int((n >> 12) & 63)])
        } else if rest == 2 {
            let n = UInt32(bytes[index]) << 16 | UInt32(bytes[index + 1]) << 8
            out.append(encodeTable[Int((n >> 18) & 63)])
            out.append(encodeTable[Int((n >> 12) & 63)])
            out.append(encodeTable[Int((n >> 6) & 63)])
        }
        return String(decoding: out, as: UTF8.self)
    }

    public static func decode(_ text: String) throws -> [UInt8] {
        let bytes = Array(text.utf8)
        var values = [Int]()
        values.reserveCapacity(bytes.count)
        for byte in bytes {
            let value = base64URLValue(of: byte)
            guard value >= 0 else { throw DecodeError.characterOutsideAlphabet }
            values.append(value)
        }
        guard values.count % 4 != 1 else { throw DecodeError.impossibleLength }
        var out = [UInt8]()
        out.reserveCapacity(values.count * 3 / 4)
        var index = 0
        while index + 4 <= values.count {
            let n = values[index] << 18 | values[index + 1] << 12 | values[index + 2] << 6 | values[index + 3]
            out.append(UInt8((n >> 16) & 0xFF))
            out.append(UInt8((n >> 8) & 0xFF))
            out.append(UInt8(n & 0xFF))
            index += 4
        }
        switch values.count - index {
        case 0:
            break
        case 2:
            // Two characters carry 12 bits: 8 for the byte, and the last
            // character's low 4 bits must be zero.
            guard values[index + 1] & 0xF == 0 else { throw DecodeError.strayTrailingBits }
            let n = values[index] << 6 | values[index + 1]
            out.append(UInt8((n >> 4) & 0xFF))
        case 3:
            // Three characters carry 18 bits: 16 for the bytes, and the last
            // character's low 2 bits must be zero.
            guard values[index + 2] & 0x3 == 0 else { throw DecodeError.strayTrailingBits }
            let n = values[index] << 12 | values[index + 1] << 6 | values[index + 2]
            out.append(UInt8((n >> 10) & 0xFF))
            out.append(UInt8((n >> 2) & 0xFF))
        default:
            throw DecodeError.impossibleLength
        }
        return out
    }

    private static func base64URLValue(of byte: UInt8) -> Int {
        switch byte {
        case UInt8(ascii: "A")...UInt8(ascii: "Z"): return Int(byte - UInt8(ascii: "A"))
        case UInt8(ascii: "a")...UInt8(ascii: "z"): return Int(byte - UInt8(ascii: "a")) + 26
        case UInt8(ascii: "0")...UInt8(ascii: "9"): return Int(byte - UInt8(ascii: "0")) + 52
        case UInt8(ascii: "-"): return 62
        case UInt8(ascii: "_"): return 63
        default: return -1
        }
    }
}

// MARK: - Hex

public enum Hex {

    public static func encode(_ bytes: [UInt8]) -> String {
        let digits = Array("0123456789abcdef".utf8)
        var out = [UInt8]()
        out.reserveCapacity(bytes.count * 2)
        for byte in bytes {
            out.append(digits[Int(byte >> 4)])
            out.append(digits[Int(byte & 0x0F)])
        }
        return String(decoding: out, as: UTF8.self)
    }

    /// Decodes lowercase hex exactly; refuses uppercase, odd length and non-hex characters.
    public static func decodeLowercase(_ text: String) -> [UInt8]? {
        let bytes = Array(text.utf8)
        guard bytes.count % 2 == 0 else { return nil }
        var out = [UInt8]()
        out.reserveCapacity(bytes.count / 2)
        var index = 0
        while index < bytes.count {
            guard let high = hexNibble(bytes[index]), let low = hexNibble(bytes[index + 1]) else { return nil }
            out.append(high << 4 | low)
            index += 2
        }
        return out
    }

    private static func hexNibble(_ byte: UInt8) -> UInt8? {
        switch byte {
        case UInt8(ascii: "0")...UInt8(ascii: "9"): return byte - UInt8(ascii: "0")
        case UInt8(ascii: "a")...UInt8(ascii: "f"): return byte - UInt8(ascii: "a") + 10
        default: return nil
        }
    }
}

// MARK: - Spec times (spec section 2: UTC, YYYY-MM-DDTHH:MM:SSZ exactly)

/// A whole-second UTC time in the spec's exact form. Parsing is strict (v5.4): the
/// exact shape, and a real calendar time, so a leap second, February 30 and year
/// 0000 are refused.
public struct SpecTime: Equatable, Comparable, Sendable {

    public let text: String
    /// Whole seconds since the Unix epoch (UTC).
    public let secondsSinceEpoch: Int64

    public init?(text: String) {
        let bytes = Array(text.utf8)
        guard bytes.count == 20 else { return nil }
        for index in [0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18] {
            guard bytes[index] >= UInt8(ascii: "0"), bytes[index] <= UInt8(ascii: "9") else { return nil }
        }
        guard bytes[4] == UInt8(ascii: "-"), bytes[7] == UInt8(ascii: "-"),
              bytes[10] == UInt8(ascii: "T"), bytes[13] == UInt8(ascii: ":"),
              bytes[16] == UInt8(ascii: ":"), bytes[19] == UInt8(ascii: "Z") else { return nil }

        func digits(_ range: Range<Int>) -> Int64 {
            var value: Int64 = 0
            for index in range { value = value * 10 + Int64(bytes[index] - UInt8(ascii: "0")) }
            return value
        }
        let year = digits(0..<4)
        let month = digits(5..<7)
        let day = digits(8..<10)
        let hour = digits(11..<13)
        let minute = digits(14..<16)
        let second = digits(17..<19)
        guard year >= 1 else { return nil }
        guard month >= 1, month <= 12 else { return nil }
        guard day >= 1, day <= SpecTime.daysInMonth(year: year, month: month) else { return nil }
        guard hour <= 23, minute <= 59, second <= 59 else { return nil }
        self.text = text
        self.secondsSinceEpoch =
            SpecTime.daysFromCivil(year: year, month: month, day: day) * 86_400
            + hour * 3_600 + minute * 60 + second
    }

    /// Formats whole seconds since the epoch back into the spec's exact form.
    public static func format(_ secondsSinceEpoch: Int64) -> String {
        let days = secondsSinceEpoch.flooredDivision(86_400)
        let rest = secondsSinceEpoch - days * 86_400
        let (year, month, day) = SpecTime.civilFromDays(days)
        let hour = rest / 3_600
        let minute = (rest % 3_600) / 60
        let second = rest % 60
        return String(
            format: "%04d-%02d-%02dT%02d:%02d:%02dZ",
            Int(year), Int(month), Int(day), Int(hour), Int(minute), Int(second)
        )
    }

    public static func < (lhs: SpecTime, rhs: SpecTime) -> Bool {
        lhs.secondsSinceEpoch < rhs.secondsSinceEpoch
    }

    static func isLeapYear(_ year: Int64) -> Bool {
        (year % 4 == 0 && year % 100 != 0) || year % 400 == 0
    }

    static func daysInMonth(year: Int64, month: Int64) -> Int64 {
        switch month {
        case 1, 3, 5, 7, 8, 10, 12: return 31
        case 4, 6, 9, 11: return 30
        case 2: return isLeapYear(year) ? 29 : 28
        default: return 0
        }
    }

    /// Howard Hinnant's days-from-civil algorithm (proleptic Gregorian, UTC).
    static func daysFromCivil(year: Int64, month: Int64, day: Int64) -> Int64 {
        let shiftedYear = month <= 2 ? year - 1 : year
        let era = shiftedYear.flooredDivision(400)
        let yearOfEra = shiftedYear - era * 400
        let dayOfYear = (153 * (month + (month > 2 ? -3 : 9)) + 2) / 5 + day - 1
        let dayOfEra = yearOfEra * 365 + yearOfEra / 4 - yearOfEra / 100 + dayOfYear
        return era * 146_097 + dayOfEra - 719_468
    }

    /// Howard Hinnant's civil-from-days algorithm (proleptic Gregorian, UTC).
    static func civilFromDays(_ days: Int64) -> (year: Int64, month: Int64, day: Int64) {
        let shifted = days + 719_468
        let era = shifted.flooredDivision(146_097)
        let dayOfEra = shifted - era * 146_097
        let yearOfEra = (dayOfEra - dayOfEra / 1_460 + dayOfEra / 36_524 - dayOfEra / 146_096) / 365
        let year = yearOfEra + era * 400
        let dayOfYear = dayOfEra - (365 * yearOfEra + yearOfEra / 4 - yearOfEra / 100)
        let mp = (5 * dayOfYear + 2) / 153
        let day = dayOfYear - (153 * mp + 2) / 5 + 1
        let month = mp + (mp < 10 ? 3 : -9)
        return (year + (month <= 2 ? 1 : 0), month, day)
    }
}

extension Int64 {
    /// Floor division that matches truncation toward negative infinity, not toward zero.
    fileprivate func flooredDivision(_ divisor: Int64) -> Int64 {
        let quotient = self / divisor
        let remainder = self % divisor
        return remainder != 0 && (remainder < 0) != (divisor < 0) ? quotient - 1 : quotient
    }
}
