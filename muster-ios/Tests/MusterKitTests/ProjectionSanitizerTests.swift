import XCTest
@testable import MusterKit

final class ProjectionSanitizerTests: XCTestCase {

    func testIdentifierRules() {
        XCTAssertEqual(ProjectionSanitizer.identifier("com.example.worker-1_a@host"), "com.example.worker-1_a@host")
        XCTAssertNil(ProjectionSanitizer.identifier(nil))
        XCTAssertNil(ProjectionSanitizer.identifier(""))
        XCTAssertNil(ProjectionSanitizer.identifier("."))
        XCTAssertNil(ProjectionSanitizer.identifier(".."))
        XCTAssertNil(ProjectionSanitizer.identifier("has space"))
        XCTAssertNil(ProjectionSanitizer.identifier("/usr/bin/node"))
        XCTAssertNil(ProjectionSanitizer.identifier(String(repeating: "a", count: 141)))
    }

    func testLabelRulesRejectPaths() {
        XCTAssertEqual(ProjectionSanitizer.label("Worker reports warn (retry +1)?"), "Worker reports warn (retry +1)?")
        XCTAssertNil(ProjectionSanitizer.label("/Users/example/file"))
        XCTAssertNil(ProjectionSanitizer.label("failed at ~/config.toml"))
        XCTAssertNil(ProjectionSanitizer.label("C:\\Windows\\System32"))
        XCTAssertNil(ProjectionSanitizer.label(String(repeating: "x", count: 141)))
    }

    func testScrubHostPathsProducesValidLabelText() {
        let scrubbed = ProjectionSanitizer.scrubHostPaths(
            "failed reading /Users/example/app/config.json and /mnt/"
                + "fleet-extra/data and ~/state"
        )
        XCTAssertFalse(scrubbed.contains("/Users/"))
        XCTAssertFalse(scrubbed.contains("/mnt/"))
        XCTAssertFalse(scrubbed.contains("~/"))
        XCTAssertEqual(scrubbed, "failed reading [path] and [path] and [path]")
        XCTAssertNotNil(ProjectionSanitizer.label(scrubbed))
    }

    func testBasenameIfPath() {
        XCTAssertEqual(ProjectionSanitizer.basenameIfPath("/usr/local/bin/node"), "node")
        XCTAssertEqual(ProjectionSanitizer.basenameIfPath("python3"), "python3")
        XCTAssertEqual(ProjectionSanitizer.basenameIfPath("C:\\bin\\worker.exe"), "worker.exe")
        XCTAssertNil(ProjectionSanitizer.basenameIfPath("   "))
        XCTAssertNil(ProjectionSanitizer.basenameIfPath("/usr/bin/bad name"))
        XCTAssertNil(ProjectionSanitizer.basenameIfPath(nil))
    }
}
