import Foundation
import MusterKit
import XCTest

/// The published field-level parity inventory, checked against the code it claims.
///
/// `docs/muster-ios/workflows.json` names every task the Mac companion carries.
/// `docs/muster-ios/coverage.json` says what the phone does with each one.  This test
/// keeps the two files and the sources in step, so a projection that stops existing, a
/// test that was renamed or an exception that lost its reason fails here instead of
/// passing CI while the phone quietly drifts from the Mac.
final class CoverageInventoryTests: XCTestCase {
    private struct Workflows: Decodable {
        struct Panel: Decodable { let id: String }
        struct OtherTask: Decodable { let surface: String }
        let version: Int
        let panels: [Panel]
        let otherTasks: [OtherTask]
    }

    private struct Inventory: Decodable {
        struct Entry: Decodable {
            let kind: String
            let projection: String?
            let tests: [String]
            let reason: String?
        }
        let version: Int
        let coverage: [String: Entry]
    }

    /// The four dispositions a task can have on the phone.  Each is counted on its own.
    private static let kinds = ["read", "completion", "handoff", "omission"]

    private var root: URL {
        URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    }

    private func workflows() throws -> Workflows {
        let url = root.appendingPathComponent("docs/muster-ios/workflows.json")
        let workflows = try JSONDecoder().decode(Workflows.self, from: Data(contentsOf: url))
        XCTAssertEqual(workflows.version, 1, "docs/muster-ios/workflows.json must stay at version 1.")
        return workflows
    }

    private func inventory() throws -> Inventory {
        let url = root.appendingPathComponent("docs/muster-ios/coverage.json")
        let data = try Data(contentsOf: url)
        // The whole file is the schema.  A decoder ignores a key it does not know, so an
        // unknown top-level section or entry field is refused here instead.
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(Set(object.keys), ["version", "coverage"],
                       "coverage.json carries only version and coverage.")
        let coverage = try XCTUnwrap(object["coverage"] as? [String: Any])
        for (task, value) in coverage {
            let entry = try XCTUnwrap(value as? [String: Any], task)
            XCTAssertTrue(Set(entry.keys).isSubset(of: ["kind", "projection", "tests", "reason"]),
                          "coverage.json entry \(task) carries only the schema's keys.")
        }
        let inventory = try JSONDecoder().decode(Inventory.self, from: data)
        XCTAssertEqual(inventory.version, 1, "docs/muster-ios/coverage.json must stay at version 1.")
        return inventory
    }

    /// Every task the Mac carries: one per panel, then one per other surface.
    private func items() throws -> [String] {
        let workflows = try workflows()
        let items = workflows.panels.map(\.id) + workflows.otherTasks.map(\.surface)
        XCTAssertEqual(Set(items).count, items.count, "The workflow inventory names a task twice.")
        return items
    }

    private func swiftSources(in relativePath: String) throws -> String {
        let directory = root.appendingPathComponent(relativePath)
        let files = try FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "swift" }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
        XCTAssertFalse(files.isEmpty, "No Swift sources were found in \(relativePath).")
        return try files.map { try String(contentsOf: $0, encoding: .utf8) }.joined(separator: "\n")
    }

    func testEveryWorkflowItemHasExactlyOneCoverageEntry() throws {
        let coverage = try inventory().coverage
        let items = try items()
        for item in items {
            XCTAssertNotNil(coverage[item], "The task '\(item)' has no coverage entry.")
        }
        for key in coverage.keys.sorted() where !items.contains(key) {
            XCTFail("The coverage entry '\(key)' names a task the workflow inventory does not carry.")
        }
        XCTAssertEqual(coverage.count, items.count, "Every task needs one entry and no task needs two.")
    }

    func testEveryProjectionExistsInMusterKitSources() throws {
        let coverage = try inventory().coverage
        let sources = try swiftSources(in: "muster-ios/Sources/MusterKit")
        for key in coverage.keys.sorted() {
            guard let projection = coverage[key]?.projection else { continue }
            XCTAssertTrue(
                sources.contains(projection),
                "The entry '\(key)' names the projection '\(projection)', which is not in muster-ios/Sources/MusterKit."
            )
        }
    }

    func testEveryNamedTestExistsInMusterKitTests() throws {
        let coverage = try inventory().coverage
        let tests = try swiftSources(in: "muster-ios/Tests/MusterKitTests")
        for key in coverage.keys.sorted() {
            for name in coverage[key]?.tests ?? [] {
                XCTAssertTrue(
                    tests.contains("func \(name)("),
                    "The entry '\(key)' names the test '\(name)', which is not in muster-ios/Tests/MusterKitTests."
                )
            }
        }
    }

    func testHandoffsAndOmissionsNameTheirException() throws {
        let coverage = try inventory().coverage
        for key in coverage.keys.sorted() {
            guard let entry = coverage[key], entry.kind == "handoff" || entry.kind == "omission" else { continue }
            let reason = entry.reason?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            XCTAssertFalse(reason.isEmpty, "The \(entry.kind) '\(key)' must name the exception that keeps it off the phone.")
        }
    }

    func testReadsAndCompletionsNameTheirProjectionAndTheirTests() throws {
        let coverage = try inventory().coverage
        for key in coverage.keys.sorted() {
            guard let entry = coverage[key], entry.kind == "read" || entry.kind == "completion" else { continue }
            XCTAssertNotNil(
                entry.projection,
                "The \(entry.kind) '\(key)' must name the MusterKit projection that implements it."
            )
            XCTAssertFalse(
                entry.tests.isEmpty,
                "The \(entry.kind) '\(key)' must name at least one test that covers it."
            )
        }
    }

    func testTheFourKindsAreCountedSeparatelyAndCoverEveryEntry() throws {
        let coverage = try inventory().coverage
        var counts = [String: Int]()
        for key in coverage.keys.sorted() {
            guard let entry = coverage[key] else { continue }
            XCTAssertTrue(
                Self.kinds.contains(entry.kind),
                "The entry '\(key)' has the unknown kind '\(entry.kind)'. Use read, completion, handoff or omission."
            )
            counts[entry.kind, default: 0] += 1
            // Only an omission may name no test: nothing on the phone covers it yet.
            if entry.tests.isEmpty {
                XCTAssertEqual(
                    entry.kind, "omission",
                    "The entry '\(key)' names no test, which only an omission may do."
                )
            }
        }
        // A kind may legitimately count zero once its gap closes, so only the
        // partition is asserted: each entry falls in one of the four buckets.
        XCTAssertEqual(
            Self.kinds.reduce(0) { $0 + (counts[$1] ?? 0) }, coverage.count,
            "Every entry belongs to exactly one of the four kinds."
        )
    }
}
