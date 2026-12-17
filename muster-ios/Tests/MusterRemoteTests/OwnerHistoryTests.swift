import XCTest
@testable import MusterRemote

/// The printed pin, history and reopen record files, as bytes.
enum OwnerHistoryVectors {
    static let pinFileBytes: [UInt8] = Array(
        (TestKeys.specOwnerKey + "\n").utf8
    )

    static let rotatedPinFileBytes: [UInt8] = Array(
        (TestKeys.specOwnerAfterRotationKey + "\n").utf8
    )

    static let oneLineHistory: [[UInt8]] = [
        Array((
            #"{"fromVersion":1,"ownerKey":"\#(TestKeys.specOwnerKey)","toSHA256":null,"toVersion":null}"#
        ).utf8),
    ]

    /// The history for T24 only: the owner key rotated after version 1.
    static let rotatedHistory: [[UInt8]] = [
        Array((
            #"{"fromVersion":1,"ownerKey":"\#(TestKeys.specOwnerKey)","toSHA256":"0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e","toVersion":1}"#
        ).utf8),
        Array((
            #"{"fromVersion":2,"ownerKey":"\#(TestKeys.specOwnerAfterRotationKey)","toSHA256":null,"toVersion":null}"#
        ).utf8),
    ]

    /// The two record lines for version 4 and device C (proposal; the newest line
    /// counts).
    static let reopenRecordLines: [[UInt8]] = [
        Array(#"{"code":"9d0b3e51a7c2f4086e1d5b9a3c7f2e04","createdAt":"2026-11-07T20:30:00Z","deviceId":"d-f4e396a67ceefe6a551abbc0","version":4}"#.utf8),
        Array(#"{"code":"4f2a9c0e7b1d6e3a8c5f0b2d9e7a1c4b","createdAt":"2026-11-07T20:45:00Z","deviceId":"d-f4e396a67ceefe6a551abbc0","version":4}"#.utf8),
    ]
}

/// The pin, owner history and reopen record vectors (spec section 16, "Pin, Owner
/// History And Reopen Record"), and the checks of spec section 10.
final class OwnerHistoryTests: XCTestCase {

    // MARK: The pin

    func testPinParsesThePrintedOwnerPub() throws {
        let pin = try OwnerPin.parse(OwnerHistoryVectors.pinFileBytes)
        XCTAssertEqual(pin.ownerKey.base64url, TestKeys.specOwnerKey)
        XCTAssertEqual(pin.fileBytes, OwnerHistoryVectors.pinFileBytes)
    }

    func testPinRefusesBadFiles() {
        XCTAssertThrowsError(try OwnerPin.parse(Array(TestKeys.specOwnerKey.utf8))) // no line feed
        XCTAssertThrowsError(try OwnerPin.parse(Array((TestKeys.specOwnerKey + "\n").utf8 + [UInt8(ascii: "\n")]))) // trailing blank line
        XCTAssertThrowsError(try OwnerPin.parse(Array("not a key\n".utf8)))
        XCTAssertThrowsError(try OwnerPin.parse([UInt8](repeating: 0x41, count: OwnerPin.maximumBytes + 1)))
    }

    // MARK: The one-line history

    func testOneLineHistoryParsesAndValidates() throws {
        let history = try OwnerHistory.parse(jsonLines: OwnerHistoryVectors.oneLineHistory)
        let pin = try OwnerPin.parse(OwnerHistoryVectors.pinFileBytes)
        XCTAssertNoThrow(try history.validate(against: pin))
        // The open line assigns its key to every version.
        for version in [Int64(1), 2, 5, 99] {
            XCTAssertEqual(history.assignedKey(forVersion: version), pin.ownerKey)
        }
        XCTAssertNil(history.toSHA256(forVersion: 1))
    }

    func testHistoryLinesMustBeCanonicalAndExact() throws {
        // Extra spacing is fine for the strict parser of a request, but a history
        // line that is not canonical JSON is a bad line: the module's format is one
        // canonical JSON line per owner key, so the line is compared byte for byte.
        let spaced = Array((#"{ "fromVersion": 1 }"#).utf8)
        XCTAssertThrowsError(try OwnerHistoryLine.parse(try CanonicalParser.parse(spaced)))
        XCTAssertThrowsError(try OwnerHistory.parse(jsonLines: [spaced]))
        // Unknown keys refused.
        XCTAssertThrowsError(try OwnerHistoryLine.parse(try CanonicalParser.parse(
            Array((#"{"fromVersion":1,"ownerKey":"\#(TestKeys.specOwnerKey)","toSHA256":null,"toVersion":null,"extra":1}"#).utf8)
        )))
        // A well-formed but noncanonical line (reordered keys) is refused by the
        // byte-for-byte re-encode comparison, the way muster_trust_files.py refuses it.
        let reordered = Array((
            #"{"toSHA256":null,"fromVersion":1,"ownerKey":"\#(TestKeys.specOwnerKey)","toVersion":null}"#
        ).utf8)
        XCTAssertThrowsError(try OwnerHistory.parse(jsonLines: [reordered]))
    }

    func testInvertedVersionRangeIsRefused() throws {
        // muster_trust_files.py refuses a closed line whose toVersion is below its
        // fromVersion, so the phone refuses it too (Kody on PR 3124).
        let key = try P256PublicKeySPKI(base64url: TestKeys.specOwnerKey)
        XCTAssertThrowsError(try OwnerHistoryLine(
            fromVersion: 2, ownerKey: key, toSHA256: String(repeating: "a", count: 64), toVersion: 1
        ))
        let line = Array((
            #"{"fromVersion":2,"ownerKey":"\#(TestKeys.specOwnerKey)","toSHA256":"\#(String(repeating: "a", count: 64))","toVersion":1}"#
        ).utf8)
        XCTAssertThrowsError(try OwnerHistory.parse(jsonLines: [line]))
    }

    func testHistoryMustBeContiguousFromVersionOneWithOneOpenEntry() throws {
        // Starts at 2.
        XCTAssertThrowsError(try OwnerHistory(lines: [
            try OwnerHistoryLine(fromVersion: 2, ownerKey: try P256PublicKeySPKI(base64url: TestKeys.specOwnerKey), toSHA256: nil, toVersion: nil),
        ]))
        // Two open entries.
        let key = try P256PublicKeySPKI(base64url: TestKeys.specOwnerKey)
        XCTAssertThrowsError(try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: key, toSHA256: nil, toVersion: nil),
            OwnerHistoryLine(fromVersion: 2, ownerKey: key, toSHA256: nil, toVersion: nil),
        ]))
        // A gap.
        XCTAssertThrowsError(try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: key, toSHA256: "00", toVersion: 1),
            OwnerHistoryLine(fromVersion: 3, ownerKey: key, toSHA256: nil, toVersion: nil),
        ]))
        // An open line in the middle.
        XCTAssertThrowsError(try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: key, toSHA256: nil, toVersion: nil),
            OwnerHistoryLine(fromVersion: 2, ownerKey: key, toSHA256: "00", toVersion: 2),
        ]))
        // A line with only one of toSHA256 and toVersion set.
        XCTAssertThrowsError(try OwnerHistoryLine(fromVersion: 1, ownerKey: key, toSHA256: nil, toVersion: 3))
        // A well-formed closed line plus an open one is accepted.
        XCTAssertNoThrow(try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: key, toSHA256: String(repeating: "a", count: 64), toVersion: 1),
            OwnerHistoryLine(fromVersion: 2, ownerKey: key, toSHA256: nil, toVersion: nil),
        ]))
    }

    // MARK: The rotated history (T24 only)

    func testRotatedHistoryAssignsKeysByVersion() throws {
        let history = try OwnerHistory.parse(jsonLines: OwnerHistoryVectors.rotatedHistory)
        let rotatedPin = try OwnerPin.parse(OwnerHistoryVectors.rotatedPinFileBytes)
        XCTAssertNoThrow(try history.validate(against: rotatedPin))
        XCTAssertEqual(history.assignedKey(forVersion: 1)?.base64url, TestKeys.specOwnerKey)
        XCTAssertEqual(history.assignedKey(forVersion: 2)?.base64url, TestKeys.specOwnerAfterRotationKey)
        XCTAssertEqual(history.assignedKey(forVersion: 9)?.base64url, TestKeys.specOwnerAfterRotationKey)
        XCTAssertEqual(history.toSHA256(forVersion: 1), "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e")
        XCTAssertNil(history.toSHA256(forVersion: 2))

        // The old pin no longer validates against the rotated history's open entry.
        let oldPin = try OwnerPin.parse(OwnerHistoryVectors.pinFileBytes)
        XCTAssertThrowsError(try history.validate(against: oldPin)) { error in
            XCTAssertEqual(error as? OwnerTrustFileError, .openEntryKeyDiffersFromPin)
        }
    }

    // MARK: The reopen code check group (spec section 9's display; the printed vectors)

    func testReopenCheckGroupsMatchThePrintedValues() {
        let deviceC = "d-f4e396a67ceefe6a551abbc0"
        let deviceB = "d-629e62343180ad883d8f7a47"
        let secondCode = "4f2a9c0e7b1d6e3a8c5f0b2d9e7a1c4b"
        let retiredCode = "9d0b3e51a7c2f4086e1d5b9a3c7f2e04"

        XCTAssertEqual(ReopenCode.checkGroup(version: 4, deviceId: deviceC, code: secondCode), "a780")
        XCTAssertEqual(ReopenCode.checkGroup(version: 5, deviceId: deviceC, code: secondCode), "a121")
        XCTAssertEqual(ReopenCode.checkGroup(version: 4, deviceId: deviceB, code: secondCode), "dcab")
        XCTAssertEqual(ReopenCode.checkGroup(version: 4, deviceId: deviceC, code: retiredCode), "f6c1")
        XCTAssertEqual(
            ReopenCode.display(version: 4, deviceId: deviceC, code: secondCode),
            "4f2a-9c0e-7b1d-6e3a-8c5f-0b2d-9e7a-1c4b a780"
        )
    }
}
