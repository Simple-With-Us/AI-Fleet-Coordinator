import Foundation
import MusterKit
import XCTest

final class MacPublishedReadingsTests: XCTestCase {
    private let timeText = "2026-12-18T12:00:00Z"
    private var time: Date { ISO8601DateFormatter().date(from: timeText)! }

    private func macMeta(_ source: String, collectedAt: Date? = nil, publishedAt: Date? = nil) -> PublishedReadingMetadata {
        PublishedReadingMetadata(
            host: "mac",
            source: source,
            schema: 1,
            collectedAt: collectedAt ?? time,
            publishedAt: publishedAt ?? time
        )
    }

    private func serverMeta(_ source: String) -> PublishedReadingMetadata {
        PublishedReadingMetadata(host: "server", source: source, schema: 1, collectedAt: time, publishedAt: time)
    }

    func testMacReadingsPopulateAllRemainingPanelsWithoutAuthorizingActionsOrAlteringServer() throws {
        var readings = PublishedReadings()

        try readings.ingest(macMeta("place-summary"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","state":"attention","summary":"1 Drifted Agent","driftedAgents":1}
        """.utf8), now: time)

        try readings.ingest(macMeta("fleet-services"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","services":[
          {"id":"fixture-tools-mcp","title":"Fixture Tools MCP","state":"running","policy":"Keep Running","ownerStopped":false,"detail":"Online"},
          {"id":"fixture-worker-local","title":"Fixture Worker Local","state":"stopped","policy":"Manual","ownerStopped":true,"detail":"Owner Stopped"}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("mac-agents"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","agents":[
          {"label":"com.example.fixture-agent","state":"drifted","installed":true,"drifted":true,"lastExitCode":1}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("compliance-grid"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","cells":[
          {"seat":"CODEX","ruleId":"hooks-lane-guard","kind":"hooks","state":"drift","required":"L2","achieved":"L1","rootedFile":"~/.codex/hooks.json","explanation":"Hook mismatch"},
          {"seat":"CODEX","ruleId":"mcp-simple-tools","kind":"mcp","state":"passed","required":"L2","achieved":"L2","rootedFile":"/private/secret/NEVER_SHOW"}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("drift-history"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","turns":[
          {"id":"turn-1","seat":"CODEX","ruleId":"hooks-lane-guard","kind":"hooks","fromState":"passed","toState":"drift","at":"\(timeText)"}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("seat-activity"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","seats":[
          {"seat":"AG","holder":"server","connected":true,"paused":false,"isAtQuota":false,
           "lastPostChannel":"Work-In-Progress","lastPostAt":"\(timeText)",
           "sessionTitle":"PRIVATE_TITLE_MUST_NOT_APPEAR","botEmail":"secret@example.com",
           "leases":[{"letter":"EE","platform":"antigravity","alive":true}]}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("controls"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","items":[
          {"key":"WAKE_CAP","origin":"Infisical","value":"20","state":"live","ageSeconds":12,"isSecretNameOnly":false},
          {"key":"API_SECRET_NAME","origin":"Infisical","value":"NEVER_RENDER_SECRET","state":"set","isSecretNameOnly":true}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("bearers"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","bearers":[
          {"identity":"AG","kind":"Seat Bearer","active":true,"expiresAt":"2027-01-01T00:00:00Z","token":"NEVER_SHOW_TOKEN"}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("virtual-machines"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","machines":[
          {"id":"vm-1","name":"Desktop 1","host":"mac","group":"CUA","state":"running"}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("app-processes"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","processes":[
          {"pid":4242,"executable":"node","matchBasis":"pm2","ownerService":"fixture-tools-mcp","port":8787,"state":"running"}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("worker-health"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","workers":[
          {"name":"fixture-relay","state":"ok","detail":"Healthy"},
          {"name":"fixture-warn","state":"warn","detail":"Slow reply"},
          {"name":"fixture-warning","state":"warning"},
          {"name":"fixture-degraded","state":"degraded"}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("fleet-view-lanes"), payload: Data("""
        {"generatedAt":"\(timeText)","lanes":[
          {"app":"Fixture-Workspace","seat":"AG","slug":"mac-proj","branch":"ag/mac-proj","changed":3}
        ]}
        """.utf8), now: time)

        try readings.ingest(macMeta("ops-audit-tail"), payload: Data("""
        {"rows":[{"time":"\(timeText)","verb":"restart","target":"fixture-tools-mcp","result":"done","via":"muster"}]}
        """.utf8), now: time)

        let snapshot = readings.snapshot(at: time)
        XCTAssertEqual(snapshot.connection, .reported)
        XCTAssertEqual(snapshot.mac.state, .attention)
        XCTAssertEqual(snapshot.mac.line, "1 Drifted Agent")
        XCTAssertEqual(snapshot.mac.source, "Reported by the Mac")

        // Server place and widget summary remain completely untouched by Mac readings.
        XCTAssertEqual(snapshot.server.state, .unavailable)
        XCTAssertEqual(snapshot.server.line, "No Server Report")
        XCTAssertNil(snapshot.serverWidgetSummary)
        XCTAssertEqual(snapshot.verdict, "No Fleet Verdict")

        // All Mac panels populated, zero controls offered.
        XCTAssertEqual(snapshot.services.count, 2)
        XCTAssertEqual(snapshot.services.map(\.state), [.healthy, .healthy])
        XCTAssertEqual(snapshot.agents.count, 1)
        XCTAssertEqual(snapshot.agents.first?.state, .attention)
        XCTAssertEqual(snapshot.grid.count, 2)
        XCTAssertEqual(snapshot.drift.count, 1)
        XCTAssertEqual(snapshot.seats.count, 1)
        XCTAssertEqual(snapshot.knobs.count, 2)
        XCTAssertEqual(snapshot.bearers.count, 1)
        XCTAssertEqual(snapshot.machines.count, 1)
        XCTAssertEqual(snapshot.processes.count, 1)
        XCTAssertEqual(snapshot.tools.count, 4)
        XCTAssertEqual(snapshot.tools.first { $0.id == "mac-worker-fixture-relay" }?.state, .healthy)
        XCTAssertEqual(snapshot.tools.first { $0.id == "mac-worker-fixture-warn" }?.state, .attention)
        XCTAssertEqual(snapshot.tools.first { $0.id == "mac-worker-fixture-warning" }?.state, .attention)
        XCTAssertEqual(snapshot.tools.first { $0.id == "mac-worker-fixture-degraded" }?.state, .attention)
        XCTAssertEqual(snapshot.apps.count, 1)
        XCTAssertEqual(snapshot.history.count, 1)
        XCTAssertFalse(snapshot.showsInventoryOnly)
        XCTAssertEqual(snapshot.seatEvidence.first(where: { $0.id == "CODEX" })?.verifiedCount(at: time), 1)
        XCTAssertTrue(snapshot.allOffers.isEmpty)

        // Private titles, raw paths, and secret values must never leak into the snapshot.
        let dump = String(reflecting: snapshot)
        for forbidden in ["PRIVATE_TITLE_MUST_NOT_APPEAR", "secret@example.com", "NEVER_SHOW", "NEVER_RENDER_SECRET", "NEVER_SHOW_TOKEN"] {
            XCTAssertFalse(dump.contains(forbidden), "Leaked forbidden field: \(forbidden)")
        }
    }

    func testMacAndServerCoexistWithIndependentFreshnessAndCrossHostRefusal() throws {
        var readings = PublishedReadings()

        // Mac cannot ingest a server-only source, and server cannot ingest a Mac-only source.
        XCTAssertThrowsError(try readings.ingest(macMeta("server-status"), payload: Data("{}".utf8), now: time)) {
            XCTAssertEqual($0 as? PublishedReadingError, .unsupported)
        }
        XCTAssertThrowsError(try readings.ingest(serverMeta("place-summary"), payload: Data("{}".utf8), now: time)) {
            XCTAssertEqual($0 as? PublishedReadingError, .unsupported)
        }

        try readings.ingest(macMeta("place-summary"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","state":"ok","summary":"Mac OK"}
        """.utf8), now: time)
        try readings.ingest(serverMeta("server-status"), payload: Data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)",
         "services":[{"unit":"a.service","scope":"system","activeState":"active"}]}
        """.utf8), now: time)

        let fresh = readings.snapshot(at: time)
        XCTAssertEqual(fresh.mac.state, .healthy)
        XCTAssertEqual(fresh.server.state, .healthy)
        XCTAssertEqual(fresh.verdict, "Both Places Current")

        // After 16 minutes Mac place-summary (15m window) goes stale while server-status (45m window) stays current.
        let after16m = time.addingTimeInterval(16 * 60)
        let mixed = readings.snapshot(at: after16m)
        XCTAssertEqual(mixed.mac.state, .unavailable)
        XCTAssertEqual(mixed.mac.line, "Mac Report Out Of Date")
        XCTAssertEqual(mixed.server.state, .healthy)
        XCTAssertEqual(mixed.verdict, "Incomplete Reports")
    }

    func testOversizedOrMalformedMacPayloadsThrowFieldErrorInsteadOfPartialProjection() {
        var readings = PublishedReadings()

        // Oversized payload is refused before JSON decoding.
        let oversized = Data(repeating: UInt8(ascii: " "), count: PublishedReadings.maximumPayloadBytes + 1)
        XCTAssertThrowsError(try readings.ingest(macMeta("place-summary"), payload: oversized, now: time)) {
            XCTAssertEqual($0 as? PublishedReadingError, .invalidField("payload"))
        }

        // Invalid enum value throws a precise field error rather than publishing a partial projection.
        XCTAssertThrowsError(try readings.ingest(macMeta("fleet-services"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","services":[
          {"id":"fixture-a","title":"Fixture A","state":"running"},
          {"id":"fixture-b","title":"Fixture B","state":"totally-invalid-state"}
        ]}
        """.utf8), now: time)) {
            XCTAssertEqual($0 as? PublishedReadingError, .invalidField("services[1].state"))
        }

        // Missing required field throws a precise field error and leaves snapshot empty.
        XCTAssertThrowsError(try readings.ingest(macMeta("worker-health"), payload: Data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","workers":[{"state":"ok"}]}
        """.utf8), now: time)) {
            XCTAssertEqual($0 as? PublishedReadingError, .invalidField("workers[0].name"))
        }

        XCTAssertEqual(readings.snapshot(at: time), .disconnected)
    }
}
