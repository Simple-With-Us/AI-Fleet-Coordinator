import MusterKit
import XCTest

final class PublishedReadingsTests: XCTestCase {
    private let timeText = "2026-12-17T12:00:00Z"
    private var time: Date { ISO8601DateFormatter().date(from: timeText)! }

    func testWidgetSharesPlaceWordsCountAndOriginalTimeWithoutNames() throws {
        var readings = PublishedReadings()
        XCTAssertNil(readings.snapshot(at: time).serverWidgetSummary)
        try readings.ingest(metadata("ops-allowlist"), payload: data(#"{"schemaVersion":1}"#), now: time)
        XCTAssertNil(readings.snapshot(at: time).serverWidgetSummary)
        try readings.ingest(metadata("server-status"), payload: data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)",
         "services":[{"unit":"private.service","scope":"user","activeState":"failed"}]}
        """), now: time)
        let summary = try XCTUnwrap(readings.snapshot(at: time).serverWidgetSummary)
        XCTAssertEqual(summary.status, .attention)
        XCTAssertEqual(summary.macWord, "No Mac Report")
        XCTAssertEqual(summary.macState, .unavailable)
        XCTAssertEqual(summary.serverWord, "Reported Exceptions")
        XCTAssertEqual(summary.serverState, .attention)
        XCTAssertEqual(summary.openAttentionCount, 1)
        XCTAssertFalse(summary.isCurrent(at: time.addingTimeInterval(-1)))
        let observation = try XCTUnwrap(readings.snapshot(at: time).units.first?.observation)
        for seconds in [899, 900, 1_200, 2_699, 2_700, 2_701] {
            let now = time.addingTimeInterval(TimeInterval(seconds))
            XCTAssertEqual(summary.isCurrent(at: now), observation.isCurrent(at: now))
            XCTAssertEqual(summary.isCurrent(at: now), seconds <= 2_700)
        }
        XCTAssertFalse(summary.isCurrent(at: summary.expiresAt))
        XCTAssertEqual(readings.snapshot(at: time.addingTimeInterval(1200)).serverWidgetSummary, summary)
        let bytes = try JSONEncoder().encode(summary)
        let fields = try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        XCTAssertEqual(Set(fields.keys), [
            "status", "collectedAt", "macWord", "macState", "serverWord", "serverState", "openAttentionCount",
        ])
        XCTAssertFalse(String(decoding: bytes, as: UTF8.self).contains("private.service"))
        XCTAssertEqual(try JSONDecoder().decode(FleetWidgetSummary.self, from: bytes), summary)
    }

    func testWidgetSeparatesSampleAndIncompleteServerStatus() throws {
        let sample = data(#"{"collectedAt":10,"status":{"sample":{"pending":7}}}"#)
        #if DEBUG
        let value = try JSONDecoder().decode(FleetWidgetSummary.self, from: sample)
        XCTAssertEqual(value.status, .sample(pending: 7))
        XCTAssertFalse(value.isCurrent(at: value.collectedAt.addingTimeInterval(900)))
        XCTAssertNil(FleetWidgetSummary.sample(pending: -1, at: time))
        #else
        XCTAssertThrowsError(try JSONDecoder().decode(FleetWidgetSummary.self, from: sample))
        #endif
        var readings = PublishedReadings()
        try readings.ingest(metadata("server-status"), payload: data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)"}
        """), now: time)
        XCTAssertEqual(readings.snapshot(at: time).serverWidgetSummary?.status, .incomplete)
        XCTAssertNil(CompanionSnapshot.disconnected.serverWidgetSummary)
    }

    func testRealisticServerReportKeepsScopeAndProjectedEvidenceWithoutOfferingActions() throws {
        var readings = PublishedReadings()
        try readings.ingest(metadata("server-status"), payload: data("""
        {
          "schemaVersion": 1, "tool": "fleet-server-status", "generatedAt": "\(timeText)", "host": "server",
          "hostMetrics": {"cpuCount": 8, "loadAverage": "1.25", "rebootRequired": false,
            "memory": {"totalBytes": 1073741824, "availableBytes": 536870912},
            "disks": [{"mount": "System Volume", "totalBytes": 1000, "freeBytes": 400, "usedBytes": 600}]},
          "services": [
            {"unit": "fleet-status.timer", "scope": "system", "activeState": "active", "subState": "waiting",
              "description": "IGNORED_OUTPUT", "actions": ["restart"]},
            {"unit": "fleet-status.timer", "scope": "user", "activeState": "failed", "subState": "failed"}
          ],
          "coolify": [{"uuid": "abbr123", "name": "Muster Hub", "state": "running", "cpu": 2, "memory": 1024}],
          "processes": [{"name": "python3", "cpuPercent": 1, "memoryBytes": 1024, "owner": "IGNORE_OWNER"}],
          "files": [{"path": "~/.config/fleet/setup.json", "drift": "changed"},
                    {"path": "/private/path/NEVER_DISPLAY", "drift": "unchanged"}]
        }
        """), now: time)
        try readings.ingest(metadata("ops-allowlist"), payload: data("""
        {"schemaVersion": 1, "server": {"units": [{"unit":"fleet-status.timer","actions":["restart"]}]}}
        """), now: time)

        let snapshot = readings.snapshot(at: time)
        XCTAssertEqual(snapshot.connection, .reported)
        XCTAssertEqual(snapshot.server.state, .attention)
        XCTAssertEqual(snapshot.mac.line, "No Mac Report")
        let timers = snapshot.units.filter { $0.title == "fleet-status.timer" }
        XCTAssertEqual(timers.map(\.state), [.healthy, .attention])
        XCTAssertEqual(timers.map { $0.evidence.first?.value }, ["system", "user"])
        XCTAssertEqual(Set(timers.map(\.id)).count, 2)
        XCTAssertEqual(timers.first?.observation?.collectedAt, time)
        XCTAssertEqual(snapshot.units.first { $0.title == "System Volume" }?.evidence.count, 3)
        XCTAssertTrue(snapshot.units.contains { $0.title == "setup.json" && $0.state == .attention })
        XCTAssertTrue(snapshot.drift.isEmpty)
        XCTAssertEqual(snapshot.processes.map(\.title), ["python3"])
        XCTAssertTrue(snapshot.allOffers.isEmpty)
        let dump = String(reflecting: snapshot)
        for excluded in ["IGNORED_OUTPUT", "IGNORE_OWNER", "NEVER_DISPLAY", "~/.config"] {
            XCTAssertFalse(dump.contains(excluded))
        }
    }

    func testReplaysAndBadPayloadsKeepLastGoodReadingWithoutRefreshingItsAge() throws {
        var readings = PublishedReadings()
        let report = data("""
        {"schemaVersion": 1, "tool": "fleet-server-status", "generatedAt": "\(timeText)",
         "services": [{"unit":"a.service","scope":"system","activeState":"active"}]}
        """)
        try readings.ingest(metadata("server-status"), payload: report, now: time)
        let later = time.addingTimeInterval(60)
        XCTAssertThrowsError(try readings.ingest(
            metadata("server-status", publishedAt: later), payload: report, now: later
        )) { XCTAssertEqual($0 as? PublishedReadingError, .superseded) }
        XCTAssertThrowsError(try readings.ingest(
            metadata("server-status", collectedAt: later), payload: report, now: later
        )) { XCTAssertEqual($0 as? PublishedReadingError, .invalidTimestamp) }
        XCTAssertThrowsError(try readings.ingest(
            metadata("server-status", collectedAt: later), payload: data("[]"), now: later
        )) { XCTAssertEqual($0 as? PublishedReadingError, .malformedProjection) }
        XCTAssertEqual(readings.snapshot(at: later).server.state, .healthy)
        let stale = readings.snapshot(at: time.addingTimeInterval(45 * 60 + 1))
        XCTAssertEqual(stale.server.line, "Server Report Out Of Date")
        XCTAssertEqual(stale.units.first?.title, "a.service")
        XCTAssertEqual(stale.units.first?.observation?.collectedAt, time)
        XCTAssertEqual(stale.units.first?.state, .unavailable)
        XCTAssertNil(stale.units.first?.recovery)
        XCTAssertTrue(stale.allOffers.isEmpty)
    }

    func testMalformedNumericServerFieldsCannotReplaceGoodEvidence() throws {
        func report(at stamp: String, fields: String) -> Data {
            data("""
            {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(stamp)",\(fields)}
            """)
        }
        var readings = PublishedReadings()
        try readings.ingest(metadata("server-status"), payload: report(at: timeText, fields: """
        "hostMetrics":{"loadAverage":"1.25"},
        "processes":[{"name":"sample","cpuPercent":"175.5","memoryBytes":1024}]
        """), now: time)

        let newer = time.addingTimeInterval(300)
        let invalidFields = [
            #""hostMetrics":{"loadAverage":[1,2,3]}"#,
            #""hostMetrics":{"loadAverage":true}"#,
            #""hostMetrics":{"cpuCount":9007199254740992}"#,
            #""hostMetrics":{"uptimeSeconds":-1}"#,
            #""hostMetrics":{"disks":[{"mount":"System Volume","freeBytes":-1}]}"#,
            #""coolify":[{"name":"Sample","cpu":"NaN"}]"#,
            #""coolify":[{"name":"Sample","memory":"9007199254740991.1"}]"#,
            #""processes":[{"name":"sample","cpuPercent":"-0.1"}]"#,
            #""processes":[{"name":"sample","memoryBytes":"1024"}]"#
        ]
        for fields in invalidFields {
            XCTAssertThrowsError(try readings.ingest(
                metadata("server-status", collectedAt: newer),
                payload: report(at: "2026-12-17T12:05:00Z", fields: fields), now: newer
            ), fields) { XCTAssertEqual($0 as? PublishedReadingError, .malformedProjection) }
        }

        let current = readings.snapshot(at: newer)
        XCTAssertEqual(current.units.first?.evidence.first?.value, "1.25")
        XCTAssertEqual(current.processes.first?.evidence.first?.value, "175.5%")
        XCTAssertEqual(current.processes.first?.observation?.collectedAt, time)
        XCTAssertEqual(readings.snapshot(at: time.addingTimeInterval(2701)).server.line, "Server Report Out Of Date")
    }

    func testLaneLabelsPreserveSpacesAndKeepStableDistinctIDs() throws {
        let rows = [
            #"{"app":"Sample App","slug":"feature-task","seat":"CODEX","branch":"codex/task","changed":2}"#,
            #"{"app":"Sample App-feature","slug":"task","seat":"UNKNOWN","branch":"","changed":null}"#,
            #"{"app":"Sample-App","slug":"feature-task"}"#,
            #"{"app":"Sample App","slug":"feature-task"}"#,
            #"{"app":"/private/path","slug":"task"}"#,
            #"{"app":"   ","slug":"task"}"#,
            #"{"app":"Sample App","slug":"broken/name"}"#
        ]
        func payload(_ stamp: String, _ rows: [String]) -> Data {
            data("""
            {"generatedAt":"\(stamp)","lanes":[\(rows.joined(separator: ","))]}
            """)
        }
        var readings = PublishedReadings()
        try readings.ingest(metadata("fleet-view-lanes"), payload: payload(timeText, rows), now: time)
        let initial = readings.snapshot(at: time).apps
        XCTAssertEqual(initial.map(\.title), ["Sample App", "Sample App-feature", "Sample-App"])
        XCTAssertEqual(initial.map(\.state), [.healthy, .unavailable, .unavailable])
        XCTAssertEqual(initial[1].evidence.last?.value, "Unknown")
        XCTAssertEqual(initial.first?.evidence.map(\.value), ["CODEX", "codex/task", "2"])
        XCTAssertEqual(Set(initial.map(\.id)).count, 3)
        XCTAssertTrue(initial.allSatisfy { $0.id.range(of: #"\A[A-Za-z0-9._@-]+\z"#, options: .regularExpression) != nil })

        let newer = time.addingTimeInterval(60)
        try readings.ingest(metadata("fleet-view-lanes", collectedAt: newer),
                            payload: payload("2026-12-17T12:01:00Z", Array(rows.prefix(3).reversed())), now: newer)
        let refreshed = readings.snapshot(at: newer).apps
        XCTAssertEqual(refreshed.map(\.id), Array(initial.map(\.id).reversed()))
    }

    func testMalformedNumericResourceFieldsLeaveOriginalEvidenceAndAge() throws {
        func report(at stamp: String, value: String, limit: String) -> Data {
            data("""
            {"contract":"muster-resource-status/1","generatedAt":"\(stamp)",
             "fields":[{"field":"maxSessions","value":\(value),"limit":\(limit),"state":"ok"}]}
            """)
        }
        var readings = PublishedReadings()
        try readings.ingest(metadata("resource-status"), payload: report(at: timeText, value: "4", limit: "10"), now: time)

        let newer = time.addingTimeInterval(300)
        for invalid in ["true", "{}", "-1", "1.5", "9007199254740992", "1e-9999", #""Infinity""#, #""1e9999""#,
                        #""not measured""#, #""0000000000000000000000001""#, #""9007199254740991.1""#] {
            XCTAssertThrowsError(try readings.ingest(
                metadata("resource-status", collectedAt: newer),
                payload: report(at: "2026-12-17T12:05:00Z", value: "4", limit: invalid), now: newer
            ), invalid) { XCTAssertEqual($0 as? PublishedReadingError, .malformedProjection) }
        }

        let reading = readings.snapshot(at: newer).resources.first
        XCTAssertEqual(reading?.evidence.map(\.value), ["4", "10"])
        XCTAssertEqual(reading?.observation?.collectedAt, time)
        XCTAssertEqual(readings.snapshot(at: time.addingTimeInterval(2701)).resources.first?.state, .unavailable)
    }

    func testMissingAndNullNumericEvidenceRemainValid() throws {
        var readings = PublishedReadings()
        try readings.ingest(metadata("server-status"), payload: data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)",
         "hostMetrics":{"loadAverage":null,"cpuCount":8,"uptimeSeconds":0},
         "coolify":[{"name":"Sample App","state":"running","cpu":null}],
         "processes":[{"name":"sample","memoryBytes":null}]}
        """), now: time)
        try readings.ingest(metadata("resource-status"), payload: data("""
        {"contract":"muster-resource-status/1","generatedAt":"\(timeText)","fields":[
          {"field":"missingValue","limit":null,"state":"unknown"},
          {"field":"availableValue","value":"2.50","limit":9007199254740991,"state":"ok"}
        ]}
        """), now: time)

        let current = readings.snapshot(at: time)
        XCTAssertEqual(current.units.first { $0.title == "Host Metrics" }?.evidence.map(\.value), ["8", "0 s"])
        XCTAssertEqual(current.units.first { $0.title == "Sample App" }?.state, .healthy)
        XCTAssertEqual(current.processes.first?.evidence, [])
        XCTAssertEqual(current.resources.first { $0.title == "missingValue" }?.evidence, [])
        XCTAssertEqual(current.resources.first { $0.title == "availableValue" }?.evidence.map(\.value),
                       ["2.50", "9007199254740991"])
    }

    func testPublisherTimestampsPreserveMicrosecondsThroughReportAdmission() throws {
        // Same instant and offset as the server publisher's sealed resource test.
        let payload = data("""
        {"contract":"muster-resource-status/1","generatedAt":"2026-12-17T06:00:00.123456-06:00","fields":[]}
        """)
        func fromEnvelope(_ collected: String, _ published: String) throws -> PublishedReadingMetadata {
            try PublishedReadingMetadata(host: "server", source: "resource-status", schema: 1,
                                         collectedAt: collected, publishedAt: published)
        }
        let collected = "2026-12-17T12:00:00.123456Z"
        let published = "2026-12-17T12:00:00.750000Z"
        let signed = try fromEnvelope(collected, published)
        XCTAssertEqual(signed.collectedAt, time.addingTimeInterval(0.123456))
        XCTAssertEqual(signed.publishedAt, time.addingTimeInterval(0.75))
        var readings = PublishedReadings()
        try readings.ingest(signed, payload: payload, now: signed.publishedAt)
        let rounded = try fromEnvelope("2026-12-17T12:00:00.123Z", published)
        XCTAssertThrowsError(try readings.ingest(rounded, payload: payload, now: signed.publishedAt)) {
            XCTAssertEqual($0 as? PublishedReadingError, .invalidTimestamp)
        }
        XCTAssertThrowsError(try fromEnvelope(collected, "2026-12-17T12:00:00.7500001Z"))
        XCTAssertThrowsError(try fromEnvelope("2026-12-17T12:00:00-00:00", published))
    }

    func testOffsetsAndFractionsCanRepresentTheExactSignedInstant() throws {
        let precise = time.addingTimeInterval(0.123456)
        let timestamps = [
            ("2026-12-17T06:00:00-06:00", time),
            ("2026-12-17T13:30:00+0130", time),
            ("2026-12-17T12:00:00.000000Z", time),
            ("2026-12-17T13:30:00.123456+01:30", precise)
        ]
        for (generatedAt, collectedAt) in timestamps {
            var readings = PublishedReadings()
            try readings.ingest(
                metadata("server-status", collectedAt: collectedAt),
                payload: timestampedReport(generatedAt), now: collectedAt
            )
            XCTAssertEqual(readings.snapshot(at: collectedAt).units.first?.observation?.collectedAt, collectedAt)
        }
    }

    func testTimestampValidationRejectsRolloverAmbiguityAndSubmillisecondMismatch() throws {
        let march = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-03-01T12:00:00Z"))
        let invalid = [
            ("2026-02-29T12:00:00Z", march),
            ("2026-12-17T11:59:60Z", time),
            ("2026-12-17T12:00:00-00:00", time),
            ("2026-12-17T12:00:00", time),
            ("2026-12-17T12:00:00Z\n", time),
            ("2026-12-17T13:00:00+00:60", time),
            ("2026-12-17T12:00:00.000001Z", time),
            ("2026-12-17T12:00:00.123457Z", time.addingTimeInterval(0.123456))
        ]
        for (generatedAt, collectedAt) in invalid {
            var readings = PublishedReadings()
            XCTAssertThrowsError(try readings.ingest(
                metadata("server-status", collectedAt: collectedAt),
                payload: timestampedReport(generatedAt), now: collectedAt
            ), generatedAt) { XCTAssertEqual($0 as? PublishedReadingError, .invalidTimestamp) }
            XCTAssertEqual(readings.snapshot(at: collectedAt).connection, .disconnected)
        }
    }

    func testAuditRowsUseExplicitOffsetsAndRetainTheSignedCutoff() throws {
        var readings = PublishedReadings()
        try readings.ingest(metadata("resource-policy-audit-tail"), payload: data("""
        {"rows":[{"time":"2026-12-17T05:59:59.999999-06:00","verb":"applied","result":"ok"},
                 {"time":"2026-12-17T12:00:00.000001Z","verb":"future","result":"ok"},
                 {"time":"2026-12-17T12:00:00","verb":"ambiguous","result":"ok"}]}
        """), now: time)
        XCTAssertEqual(readings.snapshot(at: time).history.map(\.title), ["applied"])
    }

    func testAncillarySourcesRetainTheirOwnPartitionsAgeAndProvenance() throws {
        var readings = PublishedReadings()
        for platform in ["mac", "server"] {
            try readings.ingest(metadata("server-seat-inventory"), payload: data("""
            {"contract":"muster-seat-inventory/1","generatedAt":"\(timeText)","platform":"\(platform)",
             "seats":[{"seat":"FIXTURE-SEAT","kind":"fixture","holder":"\(platform)","version":"1.0","installed":true}]}
            """), now: time)
        }
        try readings.ingest(metadata("eavesdropper-status"), payload: data("""
        {"schema":1,"generated_at":"\(timeText)","operator_voice":{"available":true},
         "pause":{"paused":true},"seats":[{"seat":"FIXTURE-SEAT","connected":true,"wake":"inbox",
            "held_back":3,"wakes_24h":7,"leases":[{"letter":"AB","platform":"server","alive":true,
            "title":"IGNORE_TITLE"}]}]}
        """), now: time)
        try readings.ingest(metadata("doctor-report"), payload: data("""
        {"generatedAt":"\(timeText)","tools":[{"tool":"git","state":"ok","version":"2.43","basis":"PATH"}]}
        """), now: time)
        try readings.ingest(metadata("resource-status"), payload: data("""
        {"contract":"muster-resource-status/1","generatedAt":"\(timeText)",
         "fields":[{"field":"maxSessions","limit":10,"value":4,"state":"ok"}]}
        """), now: time)
        try readings.ingest(metadata("fleet-view-lanes"), payload: data("""
        {"generatedAt":"\(timeText)","lanes":[{"app":"Fixture-App","seat":"FIXTURE-SEAT",
          "slug":"fixture-parity","branch":"fixture/parity","changed":2}],"pullRequests":[1]}
        """), now: time)
        try readings.ingest(metadata("server-ops-audit-tail"), payload: data("""
        {"rows":[{"time":"\(timeText)","verb":"restart","target":"a.service",
          "result":"done","jobId":"abc123","via":"muster-ios","output":"IGNORE_OUTPUT"}]}
        """), now: time)

        let fresh = readings.snapshot(at: time)
        XCTAssertEqual(fresh.server.line, "No Server Report")
        XCTAssertEqual(fresh.seatSetup.count, 2)
        XCTAssertEqual(fresh.seats.first?.seatID, "FIXTURE-SEAT")
        XCTAssertEqual(fresh.seats.first?.source, "Reported by the Operator")
        XCTAssertTrue(fresh.operatorPaused)
        XCTAssertEqual(fresh.tools.first?.title, "git")
        XCTAssertEqual(fresh.resources.first?.evidence.map(\.value), ["4", "10"])
        XCTAssertEqual(fresh.apps.count, 1)
        XCTAssertEqual(fresh.history.first?.detail, "a.service · done · muster-ios")
        XCTAssertFalse(String(reflecting: fresh).contains("IGNORE_"))
        let later = readings.snapshot(at: time.addingTimeInterval(301))
        XCTAssertEqual(later.seats.first?.state, .unavailable)
        XCTAssertEqual(later.tools.count, 1)
        XCTAssertTrue(later.tools.allSatisfy { $0.state == .healthy })
        let doctorStale = readings.snapshot(at: time.addingTimeInterval(45 * 60 + 1))
        XCTAssertEqual(doctorStale.tools.first?.state, .unavailable)
    }

    func testReportedInventoryComparesScopedInstallationWithoutComplianceProof() throws {
        var readings = PublishedReadings()
        try readings.ingest(metadata("server-seat-inventory"), payload: data("""
        {"contract":"muster-seat-inventory/1","generatedAt":"\(timeText)","platform":"codex","seats":[
          {"seat":"A","kind":"engine","holder":"server","installed":true,"version":"1.0"},
          {"seat":"A","kind":"engine","holder":"server","installed":true,"version":"1.0"},
          {"seat":"B","kind":"engine","holder":"server","installed":false},
          {"seat":"A","kind":"plugin","holder":"server","installed":true,"version":"1.0"},
          {"seat":"B","kind":"plugin","holder":"server","installed":true,"version":"2.0"},
          {"seat":"A","kind":"engine","holder":"mac","installed":true}
        ]}
        """), now: time)
        try readings.ingest(metadata("server-seat-inventory"), payload: data("""
        {"contract":"muster-seat-inventory/1","generatedAt":"\(timeText)","platform":"claude","seats":[
          {"seat":"A","kind":"engine","holder":"server","installed":null}
        ]}
        """), now: time)
        try readings.ingest(metadata("eavesdropper-status"), payload: data("""
        {"schema":1,"generated_at":"\(timeText)","seats":[{"seat":"C","connected":true}]}
        """), now: time)

        let snapshot = readings.snapshot(at: time)
        XCTAssertEqual(snapshot.connection, .reported)
        XCTAssertEqual(snapshot.seatEvidence.map(\.id), ["A", "B", "C"])
        XCTAssertTrue(snapshot.showsInventoryOnly)
        XCTAssertEqual(snapshot.seatEvidence.map { $0.checks.count }, [4, 2, 0])
        XCTAssertTrue(snapshot.grid.isEmpty)
        XCTAssertTrue(snapshot.seatEvidence.allSatisfy { $0.verifiedCount(at: time) == 0 })
        let selection = SeatEvidenceSelection(seats: snapshot.seatEvidence, selectedIDs: ["A", "B"])
        let matches = selection.matches(filter: .all, at: time)
        XCTAssertEqual(snapshot.seatSetup.count, matches.count)
        XCTAssertEqual(Set(snapshot.seatSetup.map(\.id)).count, matches.count)
        for row in snapshot.seatSetup {
            XCTAssertTrue(matches.contains { $0.seat.id == row.seatID && $0.check.ruleID == row.ruleID })
        }
        XCTAssertTrue(matches.allSatisfy {
            $0.check.kind == .inventory && $0.check.state == .unknown && $0.check.required == nil
                && $0.check.achieved == nil && $0.check.source == "Server Seat Inventory" && $0.check.observedAt == time
        })
        XCTAssertTrue(selection.matches(filter: .drifted, at: time).isEmpty)
        XCTAssertEqual(selection.matches(filter: .needsEvidence, at: time).map(\.check.inventory?.platform), ["claude"])
        let groups = SeatEvidenceComparisonRule.group(matches)
        let engine = try XCTUnwrap(groups.first { $0.id.ruleID == "inventory:codex:engine:server" })
        XCTAssertEqual(engine.matches.map(\.check.inventory?.installationTitle), ["Installed", "Reported Not Installed"])
        XCTAssertTrue(engine.showsDifference(selectedSeatCount: 2, at: time))
        let plugin = try XCTUnwrap(groups.first { $0.id.ruleID == "inventory:codex:plugin:server" })
        XCTAssertEqual(plugin.matches.map(\.check.inventory?.version), ["1.0", "2.0"])
        XCTAssertTrue(plugin.showsDifference(selectedSeatCount: 2, at: time))
        let mac = try XCTUnwrap(groups.first { $0.id.ruleID == "inventory:codex:engine:mac" })
        XCTAssertEqual(mac.matches.map(\.seat.id), ["A"])
        XCTAssertTrue(mac.showsDifference(selectedSeatCount: 2, at: time))

        let unreported = SeatEvidenceSelection(seats: snapshot.seatEvidence, selectedIDs: ["C", "other"])
        XCTAssertEqual(unreported.seats.map(\.id), ["C"])
        XCTAssertTrue(unreported.matches(filter: .all, at: time).isEmpty)
        let expired = time.addingTimeInterval(6 * 3_600 + 1)
        XCTAssertTrue(matches.allSatisfy { $0.check.freshness(at: expired) == .stale })
        XCTAssertEqual(selection.matches(filter: .needsEvidence, at: expired).count, matches.count)
    }

    func testConflictingInventoryScopeDoesNotReplaceAnEarlierVerifiedPartition() throws {
        var readings = PublishedReadings()
        try readings.ingest(metadata("server-seat-inventory"), payload: data("""
        {"contract":"muster-seat-inventory/1","generatedAt":"\(timeText)","platform":"codex","seats":[
          {"seat":"A","kind":"engine","holder":"server","installed":true}
        ]}
        """), now: time)
        let newer = time.addingTimeInterval(60)
        let stamp = ISO8601DateFormatter().string(from: newer)
        XCTAssertThrowsError(try readings.ingest(metadata("server-seat-inventory", collectedAt: newer), payload: data("""
        {"contract":"muster-seat-inventory/1","generatedAt":"\(stamp)","platform":"codex","seats":[
          {"seat":"A","kind":"engine","holder":"server","installed":true},
          {"seat":"A","kind":"engine","holder":"server","installed":false}
        ]}
        """), now: newer)) { XCTAssertEqual($0 as? PublishedReadingError, .malformedProjection) }
        XCTAssertEqual(readings.snapshot(at: newer).seatEvidence.first?.checks.first?.observedAt, time)

        try readings.ingest(metadata("server-seat-inventory", collectedAt: newer), payload: data("""
        {"contract":"muster-seat-inventory/1","generatedAt":"\(stamp)","platform":"codex","seats":[]}
        """), now: newer)
        XCTAssertTrue(readings.snapshot(at: newer).seatEvidence.isEmpty)
        XCTAssertFalse(readings.snapshot(at: newer).showsInventoryOnly)
    }

    func testMissingAndUnrecognizedReadingsNeverRenderHealthy() throws {
        var readings = PublishedReadings()
        XCTAssertEqual(readings.snapshot(at: time).connection, .disconnected)
        XCTAssertThrowsError(try readings.ingest(metadata("unprojected"), payload: data("{}"), now: time)) {
            XCTAssertEqual($0 as? PublishedReadingError, .unsupported)
        }
        try readings.ingest(metadata("server-status"), payload: data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timeText)","services":[]}
        """), now: time)
        XCTAssertEqual(readings.snapshot(at: time).server.state, .unavailable)
    }

    private func data(_ json: String) -> Data { Data(json.utf8) }

    private func timestampedReport(_ value: String) -> Data {
        let report: [String: Any] = [
            "schemaVersion": 1, "tool": "fleet-server-status", "generatedAt": value,
            "services": [["unit": "a.service", "scope": "system", "activeState": "active"]]
        ]
        return try! JSONSerialization.data(withJSONObject: report)
    }

    private func metadata(
        _ source: String, collectedAt: Date? = nil, publishedAt: Date? = nil
    ) -> PublishedReadingMetadata {
        PublishedReadingMetadata(host: "server", source: source, schema: 1,
                                 collectedAt: collectedAt ?? time, publishedAt: publishedAt ?? collectedAt ?? time)
    }
}
