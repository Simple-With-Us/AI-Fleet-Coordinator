import XCTest
@testable import MusterRemote

final class EncodingTests: XCTestCase {

    // MARK: Base64url

    func testBase64URLEncodeDecodeRoundTrip() throws {
        let samples: [[UInt8]] = [
            [], [0x00], [0xFF], Array("hello".utf8),
            Array("MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE".utf8),
            (0..<65).map { _ in UInt8.random(in: 0...255) },
        ]
        for sample in samples {
            let text = Base64URL.encode(sample)
            XCTAssertEqual(try Base64URL.decode(text), sample)
            XCTAssertFalse(text.contains("="))
            XCTAssertFalse(text.contains("+"))
            XCTAssertFalse(text.contains("/"))
        }
    }

    func testBase64URLStrictDecode() {
        // Canonical: no padding, alphabet only, a length a whole number of bytes can
        // have, and no stray trailing bits.
        XCTAssertEqual(try? Base64URL.decode("Zg"), [UInt8(ascii: "f")])
        XCTAssertNil(try? P256PublicKeySPKI(base64url: ""))
        XCTAssertThrowsError(try Base64URL.decode("Zg=="))
        XCTAssertThrowsError(try Base64URL.decode("Z+g"))    // '+' outside the alphabet
        XCTAssertThrowsError(try Base64URL.decode("Z/g"))    // '/' outside the alphabet
        XCTAssertThrowsError(try Base64URL.decode("A"))      // length % 4 == 1
        XCTAssertThrowsError(try Base64URL.decode("ab"))     // stray trailing bits
        XCTAssertThrowsError(try Base64URL.decode("ZgB"))    // stray trailing bits
        XCTAssertEqual(try Base64URL.decode("ZgA"), [UInt8(ascii: "f"), 0x00])
    }

    // MARK: Hex

    func testHexRoundTrip() {
        XCTAssertEqual(Hex.encode([0xDE, 0xAD, 0x01]), "dead01")
        XCTAssertEqual(Hex.decodeLowercase("dead01"), [0xDE, 0xAD, 0x01])
        XCTAssertNil(Hex.decodeLowercase("DEAD"))
        XCTAssertNil(Hex.decodeLowercase("abc"))
        XCTAssertNil(Hex.decodeLowercase("zz"))
    }

    // MARK: Spec times (spec section 2, strict since v5.4)

    func testSpecTimeAcceptsRealTimes() {
        XCTAssertNotNil(SpecTime(text: "2026-11-07T21:00:00Z"))
        XCTAssertNotNil(SpecTime(text: "2024-02-29T12:00:00Z")) // leap day
        XCTAssertNotNil(SpecTime(text: "0001-01-01T00:00:00Z"))
    }

    func testSpecTimeRefusesUnrealTimes() {
        XCTAssertNil(SpecTime(text: "2026-11-07T23:59:60Z")) // no leap second
        XCTAssertNil(SpecTime(text: "2026-02-30T20:00:00Z"))
        XCTAssertNil(SpecTime(text: "0000-01-01T00:00:00Z")) // year 0000
        XCTAssertNil(SpecTime(text: "2023-02-29T00:00:00Z"))
        XCTAssertNil(SpecTime(text: "2026-11-07T24:00:00Z"))
        XCTAssertNil(SpecTime(text: "2026-11-07T21:00:00"))  // no Z
        XCTAssertNil(SpecTime(text: "2026-11-07t21:00:00Z")) // lowercase t
        XCTAssertNil(SpecTime(text: "2026-11-07 21:00:00Z")) // space not T
        XCTAssertNil(SpecTime(text: "2026-11-07T21:00:00.5Z"))
        XCTAssertNil(SpecTime(text: "26-11-07T21:00:00Z"))
    }

    func testSpecTimeEpochValuesAndFormatting() {
        XCTAssertEqual(SpecTime(text: "1970-01-01T00:00:00Z")?.secondsSinceEpoch, 0)
        XCTAssertEqual(SpecTime(text: "2000-03-01T00:00:00Z")?.secondsSinceEpoch, 951_868_800)
        let time = SpecTime(text: "2026-11-07T21:00:30Z")!
        XCTAssertEqual(SpecTime.format(time.secondsSinceEpoch), "2026-11-07T21:00:30Z")
        // Formatting is exact across a leap year and a century boundary.
        for text in [
            "2016-02-29T23:59:59Z", "2100-02-28T00:00:00Z", "2400-02-29T06:30:15Z",
        ] {
            let parsed = SpecTime(text: text)!
            XCTAssertEqual(SpecTime.format(parsed.secondsSinceEpoch), text)
        }
    }

    func testSpecTimeComparison() {
        let earlier = SpecTime(text: "2026-11-07T21:00:00Z")!
        let later = SpecTime(text: "2026-11-07T21:02:00Z")!
        XCTAssertLessThan(earlier, later)
        XCTAssertEqual(later.secondsSinceEpoch - earlier.secondsSinceEpoch, 120)
    }
}
