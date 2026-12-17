import XCTest

final class OperatorLinearReportTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_796_904_419)

    private func report(mode: String = "apply", state: String = "ok", result: String = "kept") throws -> OperatorLinearReport {
        let object: [String: Any] = [
            "mode": mode, "ran_at": now.timeIntervalSince1970,
            "seats": ["WISE": ["state": state, "days_left": 11] as [String: Any]],
            "results": ["WISE": result], "fixture_ingest_seat": "TEST-SEAT"
        ]
        return try JSONDecoder().decode(OperatorLinearReport.self, from: JSONSerialization.data(withJSONObject: object))
    }

    func testFreshApplyAndAging() throws {
        let value = try report()
        XCTAssertEqual(value.verdict(now: now), .healthy)
        XCTAssertEqual(value.verdict(now: now.addingTimeInterval(-1)), .unknown)
        XCTAssertEqual(value.verdict(now: now.addingTimeInterval(OperatorLinearReport.maxAge + 1)), .unknown)
    }

    func testStatesAndOutcomesStaySeparate() throws {
        XCTAssertEqual(try report(state: "near_expiry").verdict(now: now), .warning)
        XCTAssertEqual(try report(result: "warning:unregistered").verdict(now: now), .warning)
        for state in ["expired", "no_write_scope", "missing"] {
            XCTAssertEqual(try report(state: state).verdict(now: now), .failure)
        }
        XCTAssertEqual(try report(result: "failed:cache write").verdict(now: now), .failure)
        XCTAssertEqual(try report(result: "unexpected").verdict(now: now), .unknown)
    }

    func testDryRunAndMissingOrMalformedDataAreNotHealthy() throws {
        XCTAssertEqual(try report(mode: "dry-run").verdict(now: now), .unknown)
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: url) }
        XCTAssertNil(OperatorLinearReport.read(at: url))
        try Data("{}".utf8).write(to: url)
        XCTAssertNil(OperatorLinearReport.read(at: url))
        try Data(repeating: 0x20, count: 64 * 1024 + 1).write(to: url)
        XCTAssertNil(OperatorLinearReport.read(at: url))
    }
}
