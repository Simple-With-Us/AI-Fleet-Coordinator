import MusterKit
import XCTest

final class FleetWidgetSummaryTests: XCTestCase {
    private let timeText = "2026-12-17T12:00:00Z"
    private var time: Date { ISO8601DateFormatter().date(from: timeText)! }

    func testSummaryWrittenWithoutPlaceFieldsStillDecodesAndRenders() throws {
        let older = FleetWidgetSummary(status: .attention, collectedAt: time)
        let bytes = try JSONEncoder().encode(older)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        XCTAssertEqual(Set(object.keys), ["status", "collectedAt"])

        // The same two fields, in the shape a build that never wrote a place word left behind.
        let legacy = try JSONSerialization.data(withJSONObject: [
            "status": try XCTUnwrap(object["status"]),
            "collectedAt": try XCTUnwrap(object["collectedAt"]),
        ])
        let decoded = try JSONDecoder().decode(FleetWidgetSummary.self, from: legacy)
        XCTAssertEqual(decoded, older)
        XCTAssertEqual(decoded.status, .attention)
        XCTAssertEqual(decoded.collectedAt, time)
        XCTAssertNil(decoded.macWord)
        XCTAssertNil(decoded.macState)
        XCTAssertNil(decoded.serverWord)
        XCTAssertNil(decoded.serverState)
        XCTAssertNil(decoded.openAttentionCount)
        XCTAssertTrue(decoded.isCurrent(at: time))
        XCTAssertFalse(decoded.isCurrent(at: time.addingTimeInterval(45 * 60 + 1)))
    }

    func testSummaryRoundTripsEveryPlaceField() throws {
        let summary = FleetWidgetSummary(
            status: .reported, collectedAt: time,
            macWord: "Report Current", macState: .healthy,
            serverWord: "Reported Exceptions", serverState: .attention,
            openAttentionCount: 3
        )
        let bytes = try JSONEncoder().encode(summary)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        XCTAssertEqual(Set(object.keys), [
            "status", "collectedAt", "macWord", "macState", "serverWord", "serverState", "openAttentionCount",
        ])
        let decoded = try JSONDecoder().decode(FleetWidgetSummary.self, from: bytes)
        XCTAssertEqual(decoded, summary)
        XCTAssertEqual(decoded.macWord, "Report Current")
        XCTAssertEqual(decoded.macState, .healthy)
        XCTAssertEqual(decoded.serverWord, "Reported Exceptions")
        XCTAssertEqual(decoded.serverState, .attention)
        XCTAssertEqual(decoded.openAttentionCount, 3)
        XCTAssertEqual(FleetWidgetSummary.PlaceState(ReadingState.unavailable), .unavailable)
        XCTAssertEqual(FleetWidgetSummary.PlaceState(.attention).title, "Needs Attention")
        XCTAssertEqual(FleetWidgetSummary.PlaceState(.healthy).systemImage, "checkmark.circle")
    }

    func testProjectionFillsPlaceWordsAndTheOverviewCount() throws {
        var readings = PublishedReadings()
        try readings.ingest(
            metadata("place-summary", host: "mac"), payload: data("""
            {"schemaVersion":1,"generatedAt":"\(timeText)","state":"ok","summary":"Mac OK",
             "driftedAgents":0,"complianceDrift":0}
            """), now: time
        )
        try readings.ingest(metadata("server-status"), payload: data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)",
         "services":[{"unit":"a.service","scope":"system","activeState":"active"},
                     {"unit":"b.service","scope":"user","activeState":"failed"}]}
        """), now: time)

        let snapshot = readings.snapshot(at: time)
        let summary = try XCTUnwrap(snapshot.serverWidgetSummary)
        XCTAssertEqual(summary.status, .attention)
        XCTAssertEqual(summary.macWord, snapshot.mac.line)
        XCTAssertEqual(summary.macWord, "Mac OK")
        XCTAssertEqual(summary.macState, .healthy)
        XCTAssertEqual(summary.serverWord, snapshot.server.line)
        XCTAssertEqual(summary.serverWord, "Reported Exceptions")
        XCTAssertEqual(summary.serverState, .attention)
        XCTAssertEqual(summary.openAttentionCount, snapshot.incidents(at: time).count)
        XCTAssertEqual(summary.openAttentionCount, 1)
        XCTAssertEqual(summary.collectedAt, time)
    }

    func testProjectionCountsNothingWhenEveryReadingIsHealthy() throws {
        var readings = PublishedReadings()
        try readings.ingest(
            metadata("place-summary", host: "mac"), payload: data("""
            {"schemaVersion":1,"generatedAt":"\(timeText)","state":"ok","summary":"Mac OK"}
            """), now: time
        )
        try readings.ingest(metadata("server-status"), payload: data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)",
         "services":[{"unit":"a.service","scope":"system","activeState":"active"}]}
        """), now: time)

        let snapshot = readings.snapshot(at: time)
        let summary = try XCTUnwrap(snapshot.serverWidgetSummary)
        XCTAssertEqual(summary.status, .reported)
        XCTAssertEqual(summary.macState, .healthy)
        XCTAssertEqual(summary.serverWord, "Report Current")
        XCTAssertEqual(summary.serverState, .healthy)
        XCTAssertEqual(summary.openAttentionCount, 0)
        XCTAssertTrue(snapshot.incidents(at: time).isEmpty)
    }

    #if DEBUG
    func testDebugSampleCarriesPlaceWordsAndKeepsItsExpiry() throws {
        let summary = try XCTUnwrap(FleetWidgetSummary.sample(
            pending: 2, at: time,
            macWord: "Report Current", macState: .healthy,
            serverWord: "Reported Exceptions", serverState: .attention,
            openAttentionCount: 1
        ))
        XCTAssertEqual(summary.status, .sample(pending: 2))
        XCTAssertEqual(summary.samplePending, 2)
        XCTAssertEqual(summary.expiresAt, time.addingTimeInterval(15 * 60))
        XCTAssertFalse(summary.isCurrent(at: summary.expiresAt))
        XCTAssertEqual(summary.macWord, "Report Current")
        XCTAssertEqual(summary.serverState, .attention)
        XCTAssertEqual(summary.openAttentionCount, 1)
        let decoded = try JSONDecoder().decode(
            FleetWidgetSummary.self, from: try JSONEncoder().encode(summary)
        )
        XCTAssertEqual(decoded, summary)
        XCTAssertNil(FleetWidgetSummary.sample(pending: -1, at: time))
    }
    #endif

    func testProjectedSummaryCarriesNoNameIdOrPath() throws {
        var readings = PublishedReadings()
        try readings.ingest(
            metadata("place-summary", host: "mac"), payload: data("""
            {"schemaVersion":1,"generatedAt":"\(timeText)","state":"ok","summary":"Mac OK"}
            """), now: time
        )
        try readings.ingest(metadata("server-status"), payload: data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)",
         "services":[{"unit":"private.service","scope":"user","activeState":"failed"}],
         "files":[{"path":"~/.config/fleet/setup.json","drift":"changed"},
                  {"path":"/private/path/NEVER_DISPLAY","drift":"unchanged"}]}
        """), now: time)
        try readings.ingest(metadata("doctor-report"), payload: data("""
        {"generatedAt":"\(timeText)","tools":[{"tool":"SECRET-TOOL","state":"ok","version":"2.43","basis":"PATH"}]}
        """), now: time)

        let snapshot = readings.snapshot(at: time)
        let summary = try XCTUnwrap(snapshot.serverWidgetSummary)
        XCTAssertEqual(summary.openAttentionCount, snapshot.incidents(at: time).count)
        XCTAssertEqual(summary.openAttentionCount, 2)
        XCTAssertEqual(Set([summary.macWord, summary.serverWord].compactMap { $0 }),
                       ["Mac OK", "Reported Exceptions"])
        let text = String(decoding: try JSONEncoder().encode(summary), as: UTF8.self)
        for excluded in ["private.service", "setup.json", "~/.config", "/private/path", "NEVER_DISPLAY",
                         "SECRET-TOOL", "server-unit-", "server-config-", "server-tool-"] {
            XCTAssertFalse(text.contains(excluded), excluded)
        }
    }

    private func data(_ json: String) -> Data { Data(json.utf8) }

    private func metadata(_ source: String, host: String = "server") -> PublishedReadingMetadata {
        PublishedReadingMetadata(host: host, source: source, schema: 1,
                                 collectedAt: time, publishedAt: time)
    }
}
