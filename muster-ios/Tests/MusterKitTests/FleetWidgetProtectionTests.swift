#if os(iOS)
import Foundation
@testable import MusterKit
import XCTest

final class FleetWidgetProtectionTests: XCTestCase {
    func testIdenticalSummaryMigratesItsFileProtection() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: directory) }
        let file = directory.appendingPathComponent("glance.json")
        let summary = FleetWidgetSummary(status: .reported, collectedAt: Date(timeIntervalSince1970: 1_800_000_000))
        try JSONEncoder().encode(summary).write(to: file, options: [.atomic, .completeFileProtection])
        let originalProtection = try protection(at: file)
        try XCTSkipUnless(originalProtection == .complete, "This runtime does not expose complete file protection.")

        XCTAssertTrue(FleetWidgetSummary.publish(summary, to: file))
        XCTAssertEqual(try protection(at: file), .completeUntilFirstUserAuthentication)
        let reopened = try JSONDecoder().decode(FleetWidgetSummary.self, from: Data(contentsOf: file))
        XCTAssertEqual(reopened, summary)
        XCTAssertFalse(FleetWidgetSummary.publish(summary, to: file))
    }

    private func protection(at file: URL) throws -> FileProtectionType? {
        let attributes = try FileManager.default.attributesOfItem(atPath: file.path)
        if let protection = attributes[.protectionKey] as? String {
            return FileProtectionType(rawValue: protection)
        }
        return attributes[.protectionKey] as? FileProtectionType
    }
}
#endif
