import Foundation
import MusterKit
import XCTest

final class SnapshotCacheTests: XCTestCase {
    private let collected = Date(timeIntervalSince1970: 1_797_716_520)

    private func makeTempCache() -> (FileSnapshotCache, URL) {
        let directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("muster-cache-tests-\(UUID().uuidString)", isDirectory: true)
        return (FileSnapshotCache(url: directory.appendingPathComponent("last-verified-report-v1.json")), directory)
    }

    private func reportedSnapshot() -> CompanionSnapshot {
        var row = ReadingRow(
            id: "server-unit-system-timer", title: "reporting.timer", detail: "active",
            state: .attention, source: "Reported by the server",
            controls: [ControlPolicy.offer(
                id: "unit/reporting.timer/restart", title: "Restart Reporting Timer",
                place: "On The Server", risk: "Changes the sample only."
            )]
        )
        row.observation = ObservationStamp(collectedAt: collected, validFor: 45 * 60, generation: "server:status:1")
        row.evidence = [EvidenceField("Scope", "System"), EvidenceField("Active State", "active")]
        row.related = [ReadingKey(.appProcesses, "server-busy-process-0")]
        row.seatID = "seat-1"
        row.ruleID = "rule-1"
        row.recovery = .reporterStopped
        return CompanionSnapshot(
            connection: .reported, banner: "Read-Only Reports",
            mac: PlaceCard(state: .healthy, line: "Report Current", source: "Reported by the Mac"),
            server: PlaceCard(state: .attention, line: "Reported Exceptions", source: "Reported by the server"),
            verdict: "Needs Attention", refreshedNote: "Report times are shown with each reading.",
            operatorPaused: true, inFlightTitle: "Restart Reporting Timer",
            services: [], agents: [], grid: [], drift: [], seatSetup: [], units: [row], operatorRows: [],
            resources: [], updates: [], apps: [], seats: [], knobs: [], tools: [], processes: [],
            machines: [], bearers: [],
            history: [AuditRow(id: "audit-1", title: "Restart", detail: "applied", state: .healthy, when: "Earlier")],
            about: []
        )
    }

    func testVerifiedSnapshotRoundTrips() async throws {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        let saved = await cache.saveSnapshot(reportedSnapshot())
        XCTAssertTrue(saved)
        let loaded = await cache.loadSnapshot()
        let restored = try XCTUnwrap(loaded)
        XCTAssertEqual(restored.connection, .reported)
        // A saved report never claims to be a live one.
        XCTAssertEqual(restored.banner, "Saved report.\u{00A0} No host is connected.")
        XCTAssertEqual(restored.refreshedNote, "Showing the last saved report.")
        XCTAssertEqual(restored.verdict, "Needs Attention")
        XCTAssertTrue(restored.operatorPaused)
        XCTAssertEqual(restored.mac, PlaceCard(state: .healthy, line: "Report Current", source: "Reported by the Mac"))
        XCTAssertEqual(restored.units.map(\.id), ["server-unit-system-timer"])
        XCTAssertEqual(restored.history.map(\.id), ["audit-1"])
        // An action in flight is never restored as one.
        XCTAssertNil(restored.inFlightTitle)
        // The widget summary is not a file the app rewrites from a saved report.
        XCTAssertNil(restored.serverWidgetSummary)
    }

    func testEveryReadingFieldSurvivesAndControlsNeverComeBack() async throws {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        _ = await cache.saveSnapshot(reportedSnapshot())
        let loaded = await cache.loadSnapshot()
        let restored = try XCTUnwrap(loaded)
        let row = try XCTUnwrap(restored.units.first)
        XCTAssertEqual(row.title, "reporting.timer")
        XCTAssertEqual(row.detail, "active")
        XCTAssertEqual(row.state, .attention)
        XCTAssertEqual(row.source, "Reported by the server")
        XCTAssertEqual(row.observation, ObservationStamp(collectedAt: collected, validFor: 45 * 60, generation: "server:status:1"))
        XCTAssertEqual(row.evidence.map(\.label), ["Scope", "Active State"])
        XCTAssertEqual(row.related, [ReadingKey(.appProcesses, "server-busy-process-0")])
        XCTAssertEqual(row.seatID, "seat-1")
        XCTAssertEqual(row.ruleID, "rule-1")
        XCTAssertEqual(row.recovery, .reporterStopped)
        // A saved report can never enable an action.
        XCTAssertTrue(row.controls.isEmpty)
        XCTAssertTrue(restored.allOffers.isEmpty)
    }

    func testSavedReportStaysOutOfDateAfterItsOwnWindow() async throws {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        var snapshot = reportedSnapshot()
        snapshot.units[0].recovery = nil
        _ = await cache.saveSnapshot(snapshot)
        let loaded = await cache.loadSnapshot()
        let restored = try XCTUnwrap(loaded)
        let row = try XCTUnwrap(restored.units.first)
        XCTAssertEqual(row.displayState(at: collected), .attention)
        // A saved reading past its own window is never shown as current.
        XCTAssertEqual(row.displayState(at: collected.addingTimeInterval(46 * 60)), .unavailable)
        XCTAssertTrue(ReadingFreshness(row.observation)?.isStale(at: collected.addingTimeInterval(46 * 60)) == true)
    }

    func testOnlyAReportedSnapshotIsWritten() async throws {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        let saved = await cache.saveSnapshot(.disconnected)
        XCTAssertFalse(saved)
        let loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
        XCTAssertFalse(FileManager.default.fileExists(atPath: try XCTUnwrap(cache.url).path))
    }

    func testMissingFileReadsAsNoCache() async {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        let loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
    }

    func testDamagedFileIsIgnoredAndNeverFatal() async throws {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = try XCTUnwrap(cache.url)
        try Data("not a report".utf8).write(to: url)
        var loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
        try Data("{ \"format\": 1".utf8).write(to: url)
        loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
        try Data().write(to: url)
        loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
    }

    func testFileFromAnotherFormatIsIgnored() async throws {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        _ = await cache.saveSnapshot(reportedSnapshot())
        let url = try XCTUnwrap(cache.url)
        var json = try XCTUnwrap(
            JSONSerialization.jsonObject(with: try Data(contentsOf: url)) as? [String: Any]
        )
        json["format"] = 99
        try JSONSerialization.data(withJSONObject: json).write(to: url)
        let loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
    }

    func testUnknownStateIsIgnored() async throws {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        _ = await cache.saveSnapshot(reportedSnapshot())
        let url = try XCTUnwrap(cache.url)
        var json = try XCTUnwrap(
            JSONSerialization.jsonObject(with: try Data(contentsOf: url)) as? [String: Any]
        )
        var units = try XCTUnwrap(json["units"] as? [[String: Any]])
        units[0]["state"] = "exploded"
        json["units"] = units
        try JSONSerialization.data(withJSONObject: json).write(to: url)
        let loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
    }

    func testRemovingTheCacheClearsIt() async throws {
        let (cache, directory) = makeTempCache()
        defer { try? FileManager.default.removeItem(at: directory) }
        _ = await cache.saveSnapshot(reportedSnapshot())
        var loaded = await cache.loadSnapshot()
        XCTAssertNotNil(loaded)
        var removed = await cache.removeSnapshot()
        XCTAssertTrue(removed)
        loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
        removed = await cache.removeSnapshot()
        XCTAssertFalse(removed)
    }

    func testCacheWithoutADirectoryIsInert() async {
        let cache = FileSnapshotCache(url: nil)
        let loaded = await cache.loadSnapshot()
        XCTAssertNil(loaded)
        let saved = await cache.saveSnapshot(reportedSnapshot())
        XCTAssertFalse(saved)
        let removed = await cache.removeSnapshot()
        XCTAssertFalse(removed)
    }

    func testDefaultLocationIsUnderApplicationSupport() throws {
        let url = try XCTUnwrap(FileSnapshotCache.defaultURL)
        XCTAssertEqual(url.lastPathComponent, "last-verified-report-v1.json")
        XCTAssertEqual(url.deletingLastPathComponent().lastPathComponent, "MusterIOS")
        let support = try XCTUnwrap(
            FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
        )
        XCTAssertTrue(url.path.hasPrefix(support.path), "The cache belongs under Application Support")
    }
}
