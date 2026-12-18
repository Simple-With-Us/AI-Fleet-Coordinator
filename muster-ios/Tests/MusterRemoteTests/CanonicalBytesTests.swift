import XCTest
@testable import MusterRemote

final class CanonicalBytesTests: XCTestCase {

    /// The canonical-form vector of spec section 16: the object given out of order
    /// and with spaces, its canonical bytes exactly, and the SHA-256 the spec prints.
    func testCanonicalFormVector() throws {
        let printedInput = #"""
        {"z": "fleet-ops-plan/1", "a10": ["/usr/bin/systemctl", 7, true, null], "B": null, "a9": {"y": "a\"b\\c", "b": -3}, "a": "x"}
        """#
        let expectedCanonical = #"{"B":null,"a":"x","a10":["/usr/bin/systemctl",7,true,null],"a9":{"b":-3,"y":"a\"b\\c"},"z":"fleet-ops-plan/1"}"#
        let expectedSHA256 = "ed2ca98a1b511830878f0ac78679fc93aa79617fa3cb99001328163f55705ce4"

        // Round trip: the strict parser reads the printed form, the hand-written
        // encoder writes the canonical bytes.
        let parsed = try CanonicalParser.parse(Array(printedInput.utf8))
        XCTAssertEqual(try parsed.canonicalBytes(), Array(expectedCanonical.utf8))
        XCTAssertEqual(try parsed.canonicalSHA256Hex(), expectedSHA256)

        // Building the object directly gives the same bytes: every member written,
        // the null one included, `B` before `a`, `a10` before `a9`, `/` not escaped.
        let built = CanonicalValue.object([
            .init(key: "z", value: .string("fleet-ops-plan/1")),
            .init(key: "a10", value: .array([.string("/usr/bin/systemctl"), .int(7), .bool(true), .null])),
            .init(key: "B", value: .null),
            .init(key: "a9", value: .object([
                .init(key: "y", value: .string("a\"b\\c")),
                .init(key: "b", value: .int(-3)),
            ])),
            .init(key: "a", value: .string("x")),
        ])
        XCTAssertEqual(try built.canonicalBytes(), Array(expectedCanonical.utf8))
        XCTAssertEqual(try built.canonicalSHA256Hex(), expectedSHA256)
    }

    func testIntegerBoundIsTwoToTheFiftyThreeMinusOne() throws {
        XCTAssertNoThrow(try CanonicalValue.int(9_007_199_254_740_991).canonicalBytes())
        XCTAssertThrowsError(try CanonicalValue.int(9_007_199_254_740_992).canonicalBytes())
        XCTAssertThrowsError(try CanonicalValue.int(-9_007_199_254_740_992).canonicalBytes())
    }

    func testNonPrintableASCIIRefused() {
        XCTAssertThrowsError(try CanonicalValue.string("Caf? App".replacingOccurrences(of: "?", with: "\u{00E9}")).canonicalBytes())
        XCTAssertThrowsError(try CanonicalValue.string("tab\there").canonicalBytes())
    }

    func testSortedKeysAreAByteSortNotACaseOrNumberSort() throws {
        let value = CanonicalValue.object([
            .init(key: "a9", value: .int(1)),
            .init(key: "a10", value: .int(2)),
            .init(key: "a", value: .int(3)),
            .init(key: "B", value: .int(4)),
        ])
        XCTAssertEqual(
            try value.canonicalBytes(),
            Array(#"{"B":4,"a":3,"a10":2,"a9":1}"#.utf8)
        )
    }

    // MARK: The strict parser refuses what the spec refuses (spec sections 2 and 5)

    func testParserRefusesDuplicateKeys() {
        XCTAssertThrowsError(
            try CanonicalParser.parse(#"{"a":1,"a":2}"#.data(using: .utf8)!)
        ) { error in
            XCTAssertEqual(error as? StrictParseError, StrictParseError.duplicateKey("a"))
        }
    }

    func testParserRefusesFloatingPointNumbers() {
        XCTAssertThrowsError(try CanonicalParser.parse("1.5"))
        XCTAssertThrowsError(try CanonicalParser.parse("1e3"))
        XCTAssertThrowsError(try CanonicalParser.parse("-2.5E-1"))
        // Integers with no exponent parse fine.
        XCTAssertEqual(try CanonicalParser.parse("150"), .int(150))
    }

    func testParserRefusesLeadingZerosAndNegativeZero() {
        XCTAssertThrowsError(try CanonicalParser.parse("01"))
        XCTAssertThrowsError(try CanonicalParser.parse("-0"))
        XCTAssertThrowsError(try CanonicalParser.parse("-01"))
        XCTAssertEqual(try CanonicalParser.parse("0"), .int(0))
        XCTAssertEqual(try CanonicalParser.parse("-3"), .int(-3))
    }

    func testParserRefusesNonASCIIAndControlStrings() {
        XCTAssertThrowsError(try CanonicalParser.parse(#""Café""#))
        XCTAssertThrowsError(try CanonicalParser.parse("\"tab\there\""))
        XCTAssertThrowsError(try CanonicalParser.parse("\"\u{1F600}\""))
    }

    func testParserRefusesUnknownEscapes() {
        XCTAssertThrowsError(try CanonicalParser.parse(#""a\nb""#))
        XCTAssertThrowsError(try CanonicalParser.parse(#""a\u0041b""#))
        XCTAssertThrowsError(try CanonicalParser.parse(#""a\/b""#))
        XCTAssertNoThrow(try CanonicalParser.parse(#""a\"b\\c""#))
    }

    func testParserRefusesTrailingContentAndEmptyInput() {
        XCTAssertThrowsError(try CanonicalParser.parse("{} {}"))
        XCTAssertThrowsError(try CanonicalParser.parse(""))
        XCTAssertThrowsError(try CanonicalParser.parse("truex"))
        XCTAssertThrowsError(try CanonicalParser.parse("nul"))
    }

    func testParserKeepsBooleansApartFromNumbers() throws {
        let value = try CanonicalParser.parse(#"{"flag":true,"count":7}"#)
        XCTAssertEqual(try value.member(named: "flag")!.requireBool(), true)
        XCTAssertThrowsError(try value.member(named: "flag")!.requireInt())
        XCTAssertEqual(try value.member(named: "count")!.requireInt(), 7)
        XCTAssertThrowsError(try value.member(named: "count")!.requireBool())
        // A boolean where a number belongs is refused by the typed reader, and the
        // value type itself keeps them apart.
        XCTAssertNotEqual(CanonicalValue.bool(true), CanonicalValue.int(1))
    }

    func testParserAcceptsWhitespaceAndAnyKeyOrder() throws {
        let spaced = #"""
        {
          "b"  : 1 ,
          "a": [ 2, 3 ]
        }
        """#
        let value = try CanonicalParser.parse(Array(spaced.utf8))
        XCTAssertEqual(try value.member(named: "a")!.requireArray().map { try $0.requireInt() }, [2, 3])
        XCTAssertEqual(try value.canonicalBytes(), Array(#"{"a":[2,3],"b":1}"#.utf8))
    }

    func testParserRefusesExcessiveDepth() {
        var deep = ""
        for _ in 0..<(CanonicalParser.maximumDepth + 2) { deep += "[1," }
        deep += "2"
        for _ in 0..<(CanonicalParser.maximumDepth + 2) { deep += "]" }
        XCTAssertThrowsError(try CanonicalParser.parse(Array(deep.utf8)))
    }

    func testParserRefusesOversizedInputOnEveryEntryPoint() {
        let oversizedBytes = [UInt8](repeating: UInt8(ascii: "1"), count: CanonicalParser.maximumBytes + 1)
        XCTAssertThrowsError(try CanonicalParser.parse(oversizedBytes)) { error in
            XCTAssertEqual(error as? StrictParseError, StrictParseError.inputTooLarge)
        }
        XCTAssertThrowsError(try CanonicalParser.parse(Data(oversizedBytes))) { error in
            XCTAssertEqual(error as? StrictParseError, StrictParseError.inputTooLarge)
        }
        XCTAssertThrowsError(try CanonicalParser.parse(String(repeating: "1", count: CanonicalParser.maximumBytes + 1))) { error in
            XCTAssertEqual(error as? StrictParseError, StrictParseError.inputTooLarge)
        }
    }

    func testParserRefusesTooManyElements() {
        let packed = "[" + [String](repeating: "0", count: CanonicalParser.maximumElements + 1).joined(separator: ",") + "]"
        XCTAssertThrowsError(try CanonicalParser.parse(Array(packed.utf8))) { error in
            XCTAssertEqual(error as? StrictParseError, StrictParseError.tooManyElements)
        }
        let withinLimit = "[" + [String](repeating: "0", count: CanonicalParser.maximumElements - 1).joined(separator: ",") + "]"
        XCTAssertNoThrow(try CanonicalParser.parse(Array(withinLimit.utf8)))
    }

    func testObjectWithExactKeysRefusesUnknownAndMissing() throws {
        let value = try CanonicalParser.parse(#"{"a":1,"b":2,"c":3}"#)
        XCTAssertThrowsError(try value.objectWithExactKeys(["a", "b"]))
        XCTAssertThrowsError(try value.objectWithExactKeys(["a", "b", "c", "d"]))
        XCTAssertNoThrow(try value.objectWithExactKeys(["a", "c", "b"]))
    }
}
