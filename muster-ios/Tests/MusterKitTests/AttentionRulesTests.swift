import Foundation
import MusterKit
import XCTest

final class AttentionRulesTests: XCTestCase {

    private func rulesFileURL() -> URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // MusterKitTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // muster-ios
            .deletingLastPathComponent() // repo root
            .appendingPathComponent("muster/contract/attention-rules.json")
    }

    func testSharedContractGoldenTransitionsMatchSwiftEvaluator() throws {
        let data = try Data(contentsOf: rulesFileURL())
        let contract = try AttentionRulesContract.decode(data)
        XCTAssertEqual(contract.contract, AttentionRulesContract.expectedContract)
        XCTAssertEqual(contract.rules.count, 7)
        XCTAssertGreaterThanOrEqual(contract.goldenTransitions.count, 5)

        for golden in contract.goldenTransitions {
            let actual = AttentionRulesEvaluator.evaluate(
                previous: golden.previous,
                current: golden.current,
                thresholds: contract.thresholds
            )
            XCTAssertEqual(actual, golden.expected, "Golden case failed: \(golden.name)")
        }
    }

    func testDeduplicatorEnforces24hDedup15mAgeAnd128BitId() {
        var dedup = AttentionEventDeduplicator()
        let base = Date(timeIntervalSince1970: 1_766_060_000)
        let id = "0123456789abcdef0123456789abcdef"

        XCTAssertEqual(dedup.admit(eventId: "too-short", createdAt: base, now: base), .invalidEventId)
        XCTAssertEqual(dedup.admit(eventId: id, createdAt: base.addingTimeInterval(61), now: base), .futureDated)
        XCTAssertEqual(dedup.admit(eventId: id, createdAt: base.addingTimeInterval(-901), now: base), .expired)

        XCTAssertEqual(dedup.admit(eventId: id, createdAt: base, now: base.addingTimeInterval(30)), .accepted)
        XCTAssertEqual(dedup.admit(eventId: id, createdAt: base, now: base.addingTimeInterval(60)), .duplicate)

        // Past the 24-hour dedup window a fresh event with the same ID is no longer retained.
        let after24h = base.addingTimeInterval(86_431)
        XCTAssertEqual(dedup.admit(eventId: id, createdAt: after24h, now: after24h), .accepted)
    }

    func testDecodeRejectsOversizedOutOfRangeThresholdsAndEmptyRuleFields() {
        let oversized = Data(repeating: UInt8(ascii: " "), count: AttentionRulesContract.maximumContractBytes + 1)
        XCTAssertThrowsError(try AttentionRulesContract.decode(oversized)) {
            XCTAssertEqual($0 as? PublishedReadingError, .invalidField("contract.payload"))
        }

        let badThreshold = Data("""
        {
          "contract": "muster-attention-rules/1",
          "thresholds": {
            "diskUsedPercent": 150,
            "memoryUsedPercent": 85,
            "trustAckOverdueSeconds": 900,
            "eventDedupWindowSeconds": 86400,
            "eventMaxAgeSeconds": 900,
            "maxFutureSkewSeconds": 60
          },
          "rules": [{"id": "disk_high", "severity": "attention", "description": "Disk high"}],
          "goldenTransitions": []
        }
        """.utf8)
        XCTAssertThrowsError(try AttentionRulesContract.decode(badThreshold)) {
            XCTAssertEqual($0 as? PublishedReadingError, .invalidField("thresholds.diskUsedPercent"))
        }

        let emptyRuleDescription = Data("""
        {
          "contract": "muster-attention-rules/1",
          "thresholds": {
            "diskUsedPercent": 85,
            "memoryUsedPercent": 85,
            "trustAckOverdueSeconds": 900,
            "eventDedupWindowSeconds": 86400,
            "eventMaxAgeSeconds": 900,
            "maxFutureSkewSeconds": 60
          },
          "rules": [{"id": "disk_high", "severity": "attention", "description": ""}],
          "goldenTransitions": []
        }
        """.utf8)
        XCTAssertThrowsError(try AttentionRulesContract.decode(emptyRuleDescription)) {
            XCTAssertEqual($0 as? PublishedReadingError, .invalidField("rules[0].description"))
        }
    }
}
