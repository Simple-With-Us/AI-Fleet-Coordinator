import Foundation
import MusterKit
import XCTest

/// Live projections of controls, recovery, Server Updates and About from published readings.
final class PublishedControlsTests: XCTestCase {
    private let timeText = "2026-12-19T12:00:00Z"
    private var time: Date { ISO8601DateFormatter().date(from: timeText)! }

    private let allowlist = """
    {"schemaVersion":1,
     "mac":{"agents":[{"label":"com.jay.code-main-keeper","actions":["start","stop","restart"]},
                      {"label":"com.jay.hog-hunter","actions":["start","stop","restart"]},
                      {"label":"com.jay.fleet-tools-doctor","actions":["start"]}],
            "pm2Apps":[{"name":"shellular","actions":["start","stop","restart"]},
                       {"name":"vision-worker","actions":["restart"]}]},
     "server":{"units":[{"unit":"fleet-server-status.timer","scope":"user","actions":["start","stop","restart"]},
                        {"unit":"afc-wa-bridge.service","scope":"system","actions":["restart"]}],
               "updates":[{"name":"fleet-cli","unit":"fleet-cli-git-update.service","scope":"system"}],
               "watch":[{"unit":"docker.service","scope":"system"}],
               "coolify":{"redeploy":true}}}
    """

    // MARK: - Server unit controls

    func testServerUnitOffersOnlyTheVerbsTheAllowlistNamesForThatExactScope() throws {
        var readings = PublishedReadings()
        try readings.ingest(server("server-status"), payload: report(services: """
        {"unit":"afc-wa-bridge.service","scope":"system","activeState":"failed"},
        {"unit":"afc-wa-bridge.service","scope":"user","activeState":"active"},
        {"unit":"docker.service","scope":"system","activeState":"active"},
        {"unit":"other.service","scope":"system","activeState":"active"},
        {"unit":"fleet-server-status.timer","scope":"user","activeState":"active","subState":"waiting"}
        """), now: time)
        try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)

        let snapshot = readings.snapshot(at: time)
        XCTAssertEqual(snapshot.connection, .reported)
        let system = try XCTUnwrap(snapshot.units.first { $0.id == "server-unit-system-afc-wa-bridge.service" })
        XCTAssertEqual(system.controls.map(\.id), [
            "unit/server-unit-system-afc-wa-bridge.service/restart",
            "unit/server-unit-system-afc-wa-bridge.service/logs",
        ])
        XCTAssertEqual(system.controls.map(\.kind), [.serverChange, .sensitiveRead])
        XCTAssertEqual(system.controls.map(\.title), ["Restart afc-wa-bridge.service", "Read Logs"])
        XCTAssertEqual(Set(system.controls.map(\.place)), ["On The Server"])
        XCTAssertFalse(system.controls.contains { $0.needsSecondTap })
        XCTAssertTrue(system.controls.allSatisfy(\.canRun))

        // The same unit name in another scope, a watched unit and an unlisted unit get nothing.
        for id in ["server-unit-user-afc-wa-bridge.service", "server-unit-system-docker.service",
                   "server-unit-system-other.service"] {
            XCTAssertEqual(snapshot.units.first { $0.id == id }?.controls, [], id)
        }

        // The reporting timer is a normal unit while its report is current, minus the repair
        // verb: restarting the reporter is offered only for a proven stop.
        let timer = try XCTUnwrap(snapshot.units.first { $0.id == "server-unit-user-fleet-server-status.timer" })
        XCTAssertEqual(timer.controls.map(\.id), [
            "unit/server-unit-user-fleet-server-status.timer/start",
            "unit/server-unit-user-fleet-server-status.timer/stop",
            "unit/server-unit-user-fleet-server-status.timer/logs",
        ])
        XCTAssertEqual(timer.controls.map(\.title), ["Start Server Report Timer", "Stop Server Report Timer", "Read Logs"])
        XCTAssertEqual(timer.controls.map(\.needsSecondTap), [false, true, false])
        XCTAssertNil(timer.recovery)
        XCTAssertTrue(timer.mayOffer(try XCTUnwrap(timer.controls.first), at: time))
    }

    func testAServerRowPastItsWindowOffersNothingAndCarriesNoRecovery() throws {
        var readings = PublishedReadings()
        try readings.ingest(server("server-status"), payload: report(services: """
        {"unit":"afc-wa-bridge.service","scope":"system","activeState":"failed"}
        """), now: time)
        try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
        // The same rows carry controls while both readings are current.
        XCTAssertFalse(readings.snapshot(at: time).allOffers.isEmpty)
        let stale = readings.snapshot(at: time.addingTimeInterval(45 * 60 + 1))
        XCTAssertEqual(stale.units.first?.state, .unavailable)
        XCTAssertTrue(stale.allOffers.isEmpty)
        XCTAssertNil(stale.units.first?.recovery)
    }

    // MARK: - The allowlist gate

    func testAMissingStaleOrWrongHostAllowlistOffersNothing() throws {
        let unit = #"{"unit":"afc-wa-bridge.service","scope":"system","activeState":"failed"}"#
        var readings = PublishedReadings()
        try readings.ingest(server("server-status"), payload: report(services: unit), now: time)
        XCTAssertTrue(readings.snapshot(at: time).allOffers.isEmpty)

        // A server allowlist is refused for the Mac host, and a refused reading for another
        // host changes nothing here.
        XCTAssertThrowsError(try readings.ingest(
            PublishedReadingMetadata(host: "mac", source: "ops-allowlist", schema: 1,
                                     collectedAt: time, publishedAt: time),
            payload: data(allowlist), now: time
        )) { XCTAssertEqual($0 as? PublishedReadingError, .unsupported) }
        XCTAssertTrue(readings.snapshot(at: time).allOffers.isEmpty)

        // The report stays current while the allowlist ages past its own window.
        let later = time.addingTimeInterval(20 * 60)
        try readings.ingest(server("server-status", collectedAt: later),
                            payload: report(at: later, services: unit), now: later)
        try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
        XCTAssertEqual(readings.snapshot(at: later).allOffers.count, 2)
        let aged = readings.snapshot(at: time.addingTimeInterval(45 * 60 + 1))
        XCTAssertEqual(aged.units.first?.state, .attention)
        XCTAssertTrue(aged.allOffers.isEmpty)
    }

    func testAnAllowlistThatFailsValidationNamesNothing() throws {
        // The same rows with a valid allowlist do carry controls, so the cases below show
        // that the entry is what withholds them.
        var valid = PublishedReadings()
        try valid.ingest(server("server-status"), payload: report(services: """
        {"unit":"afc-wa-bridge.service","scope":"system","activeState":"failed"},
        {"unit":"fleet-server-status.timer","scope":"user","activeState":"active"}
        """), now: time)
        try valid.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
        XCTAssertFalse(valid.snapshot(at: time).allOffers.isEmpty)

        let invalid = [
            // A unit entry with no scope: the existing projection test's shape.
            #"{"schemaVersion":1,"server":{"units":[{"unit":"afc-wa-bridge.service","actions":["restart"]}]}}"#,
            #"{"schemaVersion":1,"server":{"units":[{"unit":"afc-wa-bridge.service","scope":"global","actions":["restart"]}]}}"#,
            #"{"schemaVersion":1,"server":{"units":[{"unit":"afc-wa-bridge.service","scope":"system","actions":["logs"]}]}}"#,
            #"{"schemaVersion":1,"server":{"units":[{"unit":"afc-wa-bridge.service","scope":"system","actions":[]}]}}"#,
            #"{"schemaVersion":1,"server":{"units":[{"unit":"afc-wa-bridge.service","scope":"system","actions":["restart"]},{"unit":"afc-wa-bridge.service","scope":"user","actions":["restart"]}]}}"#,
            #"{"schemaVersion":1,"server":{"units":[{"unit":"afc-wa-bridge.socket","scope":"system","actions":["restart"]}]}}"#,
            #"{"schemaVersion":1,"server":{"units":[{"unit":"../escape.service","scope":"system","actions":["restart"]}]}}"#,
            #"{"schemaVersion":1,"server":{"coolify":{"redeploy":null}}}"#,
            #"{"schemaVersion":1,"server":{"updates":[{"name":"fleet-cli","unit":"fleet-cli-git-update.timer","scope":"system"}]}}"#,
            #"{"schemaVersion":1,"mac":{"agents":[{"label":"com.jay.a","actions":["start"]},{"label":"com.jay.a","actions":["stop"]}]}}"#,
            #"{"schemaVersion":1,"mac":{"pm2Apps":[{"name":"Shellular","actions":["start"]}]}}"#,
            #"{"schemaVersion":1,"mac":{"agents":[{"label":"com.jay/a","actions":["start"]}]}}"#,
        ]
        for payload in invalid {
            var readings = PublishedReadings()
            try readings.ingest(server("server-status"), payload: report(services: """
            {"unit":"afc-wa-bridge.service","scope":"system","activeState":"failed"},
            {"unit":"fleet-server-status.timer","scope":"user","activeState":"active"}
            """), now: time)
            try readings.ingest(server("ops-allowlist"), payload: data(payload), now: time)
            XCTAssertTrue(readings.snapshot(at: time).allOffers.isEmpty, payload)
        }
    }

    func testAMalformedOrUnknownSchemaAllowlistIsRefusedAndWithdrawsTheOneItWouldReplace() throws {
        var readings = PublishedReadings()
        try readings.ingest(server("server-status"), payload: report(services: """
        {"unit":"afc-wa-bridge.service","scope":"system","activeState":"failed"}
        """), now: time)
        try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
        XCTAssertEqual(readings.snapshot(at: time).allOffers.count, 2)

        let newer = time.addingTimeInterval(60)
        let refused: [(String, PublishedReadingError)] = [
            (#"{"schemaVersion":1,"server":{"units":"afc-wa-bridge.service"}}"#, .malformedProjection),
            (#"{"schemaVersion":1,"server":{"units":[{"unit":"afc-wa-bridge.service","scope":"system","actions":["restart",7]}]}}"#, .malformedProjection),
            (#"[]"#, .malformedProjection),
            (#"{"schemaVersion":2}"#, .unsupported),
        ]
        for (index, entry) in refused.enumerated() {
            let at = newer.addingTimeInterval(TimeInterval(index) * 60)
            XCTAssertThrowsError(try readings.ingest(
                server("ops-allowlist", collectedAt: at), payload: data(entry.0), now: at
            ), entry.0) { XCTAssertEqual($0 as? PublishedReadingError, entry.1) }
            XCTAssertTrue(readings.snapshot(at: at).allOffers.isEmpty, entry.0)
        }

        // An entry the helper would refuse is kept as a reading that names nothing.
        let untrusted = newer.addingTimeInterval(600)
        try readings.ingest(server("ops-allowlist", collectedAt: untrusted), payload: data(
            #"{"schemaVersion":1,"server":{"units":[{"unit":"afc-wa-bridge.service","scope":"system","actions":["restart","erase"]}]}}"#
        ), now: untrusted)
        XCTAssertTrue(readings.snapshot(at: untrusted).allOffers.isEmpty)

        // A replay of an older envelope never brings the withdrawn reading back.
        XCTAssertThrowsError(try readings.ingest(
            server("ops-allowlist", collectedAt: time), payload: data(allowlist), now: untrusted
        )) { XCTAssertEqual($0 as? PublishedReadingError, .superseded) }
        XCTAssertTrue(readings.snapshot(at: untrusted).allOffers.isEmpty)

        // A newer valid reading restores the controls.
        let restored = untrusted.addingTimeInterval(60)
        try readings.ingest(server("ops-allowlist", collectedAt: restored), payload: data(allowlist), now: restored)
        XCTAssertEqual(readings.snapshot(at: restored).allOffers.count, 2)
    }

    // MARK: - Coolify redeploy

    func testRedeployIsNotOfferedUntilTheRowCarriesItsType() throws {
        func offers(_ allowlist: String, _ applications: String) throws -> [ControlOffer] {
            var readings = PublishedReadings()
            try readings.ingest(server("server-status"), payload: report(services: "", coolify: applications), now: time)
            try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
            return readings.snapshot(at: time).units.flatMap(\.controls)
        }
        // The helper redeploys only a row whose type is an application, whose uuid came
        // from a Coolify label and whose status is live.  The published row carries a
        // name, a uuid and a state, so no row can be offered, whatever the allowlist says.
        let application = #"{"uuid":"abc123def456","name":"Muster Hub","state":"running","cpu":2,"memory":1024}"#
        XCTAssertTrue(try offers(allowlist, application).isEmpty)
        let standIn = #"{"uuid":"postgres","name":"postgres","state":"running"}"#
        XCTAssertTrue(try offers(allowlist, standIn).isEmpty)
        let off = #"{"schemaVersion":1,"server":{"coolify":{"redeploy":false}}}"#
        XCTAssertTrue(try offers(off, application).isEmpty)
    }

    // MARK: - Mac controls

    func testMacAgentAndPM2OffersFollowTheAllowlistAndWhatTheRowProves() throws {
        var readings = PublishedReadings()
        try readings.ingest(mac("mac-agents"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","agents":[
          {"label":"com.jay.code-main-keeper","state":"running","installed":true,"drifted":false},
          {"label":"com.jay.fleet-tools-doctor","state":"loaded","installed":true,"drifted":false},
          {"label":"com.jay.hog-hunter","state":"running","installed":true,"drifted":false},
          {"label":"com.jay.code-main-keeper","state":"unloaded","installed":true,"drifted":true},
          {"label":"com.jay.unlisted-agent","state":"running","installed":true,"drifted":false},
          {"label":"com.jay.absent-agent","state":"unloaded","installed":false},
          {"label":"com.jay.unknown-agent","state":"unknown"}
        ]}
        """), now: time)
        try readings.ingest(mac("fleet-services"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","services":[
          {"id":"shellular","title":"Shellular","state":"running","policy":"Keep Running","ownerStopped":false,"detail":"Online"},
          {"id":"vision-worker","title":"Vision Worker","state":"stopped","policy":"Keep Running","ownerStopped":false,"detail":"Stopped"},
          {"id":"app.botfleet.server","title":"BotFleet Server","state":"running","policy":"Keep Running","ownerStopped":false,"detail":"Online"},
          {"id":"com.jay.operator","title":"Operator Eavesdropper","state":"stopped","policy":"Retired","ownerStopped":false,"detail":"Retired"},
          {"id":"unknown-app","title":"Unknown App","state":"unknown","policy":"Manual"}
        ]}
        """), now: time)
        try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)

        let snapshot = readings.snapshot(at: time)
        func agent(_ label: String) throws -> [String] {
            try XCTUnwrap(snapshot.agents.first { $0.id == "mac-agent-\(label)" }).controls.map(\.id)
        }
        // A repeated label keeps the first row's subject, as the snapshot keeps its first row.
        XCTAssertEqual(try agent("com.jay.code-main-keeper"), [
            "agent/mac-agent-com.jay.code-main-keeper/stop",
            "agent/mac-agent-com.jay.code-main-keeper/restart",
        ])
        // The allowlist names only Start for the doctor, and the row proves it is loaded, not running.
        XCTAssertEqual(try agent("com.jay.fleet-tools-doctor"), ["agent/mac-agent-com.jay.fleet-tools-doctor/start"])
        XCTAssertEqual(snapshot.agents.filter { $0.id == "mac-agent-com.jay.code-main-keeper" }.count, 1)

        // An agent the allowlist does not name carries its reason, whatever its row proves.
        for label in ["com.jay.unlisted-agent", "com.jay.absent-agent", "com.jay.unknown-agent"] {
            let row = try XCTUnwrap(snapshot.agents.first { $0.id == "mac-agent-\(label)" })
            XCTAssertEqual(row.controls.map(\.kind), [.notRemote(reason: ControlPolicy.unlistedAgentReason)], label)
            XCTAssertEqual(row.controls.map(\.id), ["unlisted/agent/mac-agent-\(label)"], label)
        }

        let hog = try XCTUnwrap(snapshot.agents.first { $0.id == "mac-agent-com.jay.hog-hunter" })
        XCTAssertEqual(hog.controls.map(\.kind), [.notRemote(reason: ControlPolicy.hogHunterReason)])
        XCTAssertEqual(hog.controls.map(\.canRun), [false])

        func service(_ id: String) throws -> [ControlOffer] {
            try XCTUnwrap(snapshot.services.first { $0.id == "mac-service-\(id)" }).controls
        }
        XCTAssertEqual(try service("shellular").map(\.id), [
            "service/mac-service-shellular/stop", "service/mac-service-shellular/restart",
        ])
        XCTAssertEqual(try service("shellular").map(\.kind), [.macChange, .macChange])
        XCTAssertEqual(try service("shellular").map(\.title), ["Stop Shellular", "Restart Shellular"])
        // The allowlist names only Restart for this application, and it is stopped.
        XCTAssertEqual(try service("vision-worker"), [])
        XCTAssertEqual(try service("unknown-app").map(\.kind), [.notRemote(reason: ControlPolicy.unlistedServiceReason)])
        XCTAssertEqual(try service("app.botfleet.server").map(\.kind), [.notRemote(reason: ControlPolicy.directRouteReason)])
        XCTAssertEqual(try service("com.jay.operator").map(\.kind), [.notRemote(reason: ControlPolicy.unlistedServiceReason)])
        XCTAssertFalse(snapshot.services.flatMap(\.controls).contains { $0.id.hasPrefix("service/") && $0.canRun == false })
    }

    func testAnIntentionalStopIsPreservedAndAMacRowPastItsWindowOffersNothing() throws {
        var readings = PublishedReadings()
        try readings.ingest(mac("fleet-services"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","services":[
          {"id":"shellular","title":"Shellular","state":"stopped","policy":"Manual","ownerStopped":true,"detail":"Owner Stopped"},
          {"id":"vision-worker","title":"Vision Worker","state":"running","policy":"Keep Running","ownerStopped":false,"detail":"Online"}
        ]}
        """), now: time)
        try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
        let snapshot = readings.snapshot(at: time)
        XCTAssertEqual(snapshot.services.first { $0.id == "mac-service-shellular" }?.controls, [])
        XCTAssertEqual(snapshot.services.first { $0.id == "mac-service-vision-worker" }?.controls.map(\.id), [
            "service/mac-service-vision-worker/restart",
        ])
        // The Mac's own window is fifteen minutes, so its rows offer nothing once past it.
        let later = readings.snapshot(at: time.addingTimeInterval(16 * 60))
        XCTAssertTrue(later.services.flatMap(\.controls).isEmpty)
    }

    // MARK: - Not remote

    func testNotRemoteClassesCarryAReasonAndNeverARunnableOffer() throws {
        var readings = PublishedReadings()
        try readings.ingest(mac("compliance-grid"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","cells":[
          {"seat":"CODEX","ruleId":"hooks-lane-guard","kind":"hooks","state":"drift","required":"L2","achieved":"L1","rootedFile":"~/.codex/hooks.json","explanation":"Hook mismatch"},
          {"seat":"CODEX","ruleId":"mcp-simple-tools","kind":"mcp","state":"passed","required":"L2","achieved":"L2"}
        ]}
        """), now: time)
        try readings.ingest(mac("drift-history"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","turns":[
          {"id":"turn-1","seat":"CODEX","ruleId":"hooks-lane-guard","kind":"hooks","fromState":"passed","toState":"drift","at":"\(timeText)"}
        ]}
        """), now: time)
        try readings.ingest(mac("controls"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","items":[
          {"key":"WAKE_CAP","origin":"Infisical","value":"20","state":"live","ageSeconds":12,"isSecretNameOnly":false},
          {"key":"API_SECRET_NAME","origin":"Infisical","state":"set","isSecretNameOnly":true}
        ]}
        """), now: time)
        try readings.ingest(mac("bearers"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","bearers":[
          {"identity":"AG","kind":"Seat Bearer","active":true,"expiresAt":"2027-01-01T00:00:00Z"}
        ]}
        """), now: time)
        try readings.ingest(server("eavesdropper-status"), payload: data("""
        {"schema":1,"generated_at":"\(timeText)","operator_voice":{"available":true},"pause":{"paused":false}}
        """), now: time)
        try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)

        let snapshot = readings.snapshot(at: time)
        XCTAssertEqual(snapshot.grid.first { $0.state == .attention }?.controls.map(\.kind),
                       [.notRemote(reason: ControlPolicy.gridReason)])
        XCTAssertEqual(snapshot.grid.first { $0.state == .healthy }?.controls, [])
        XCTAssertEqual(snapshot.drift.first?.controls.map(\.id), ["history/clear"])
        XCTAssertEqual(snapshot.drift.first?.controls.map(\.kind), [.notRemote(reason: ControlPolicy.clearHistoryReason)])
        XCTAssertEqual(snapshot.knobs.map(\.controls.count), [1, 1])
        XCTAssertEqual(snapshot.knobs.flatMap(\.controls).map(\.kind),
                       [.notRemote(reason: ControlPolicy.knobReason), .notRemote(reason: ControlPolicy.knobReason)])
        XCTAssertEqual(snapshot.bearers.first?.controls.map(\.kind), [.notRemote(reason: ControlPolicy.bearerReason)])

        // The Operator row carries its reasons only: no allowlist this phone reads names a
        // listener verb, so Pause Wakes and Resume are not offered.
        let pause = try XCTUnwrap(snapshot.operatorRows.first { $0.id == "server-operator-pause" })
        XCTAssertEqual(pause.controls.map(\.id), ["test-wake/operator", "settings/operator"])
        XCTAssertEqual(pause.controls.map(\.kind), [
            .notRemote(reason: ControlPolicy.testWakeReason), .notRemote(reason: ControlPolicy.settingsReason),
        ])
        XCTAssertEqual(snapshot.operatorRows.first { $0.id == "server-operator-voice" }?.controls, [])

        let offers = snapshot.allOffers
        XCTAssertEqual(offers.count, 7)
        XCTAssertTrue(offers.allSatisfy { !$0.canRun })
        for offer in offers {
            guard case .notRemote(let reason) = offer.kind else { return XCTFail(offer.id) }
            XCTAssertFalse(reason.isEmpty)
            XCTAssertEqual(ControlPolicy.classify(offer.id), offer.kind)
            // A reported snapshot plans nothing at all, and a reason-only offer plans nothing
            // even on a sample.
            XCTAssertThrowsError(try CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: false).get())
            var sample = snapshot
            sample.connection = .fixture
            XCTAssertThrowsError(try CompanionEngine.plan(offer: offer, snapshot: sample, inFlight: false).get())
        }
    }

    func testPolicyNamesHogHunterAndTheReasonOnlyIdsWhateverRowTheySitOn() {
        for id in ["agent/hog-hunter/stop", "agent/mac-agent-com.jay.hog-hunter/restart",
                   "agent/mac-agent-com.jay.HogHunter/start"] {
            XCTAssertEqual(ControlPolicy.classify(id), .notRemote(reason: ControlPolicy.hogHunterReason), id)
        }
        XCTAssertEqual(ControlPolicy.classify("unlisted/agent/mac-agent-com.jay.a"),
                       .notRemote(reason: ControlPolicy.unlistedAgentReason))
        XCTAssertEqual(ControlPolicy.classify("unlisted/service/mac-service-a"),
                       .notRemote(reason: ControlPolicy.unlistedServiceReason))
        XCTAssertEqual(ControlPolicy.classify("direct-route/mac-service-app.botfleet.server"),
                       .notRemote(reason: ControlPolicy.directRouteReason))
        XCTAssertEqual(ControlPolicy.classify("agent/mac-agent-com.jay.code-main-keeper/stop"), .macChange)
        XCTAssertEqual(ControlPolicy.classify("service/mac-service-shellular/restart"), .macChange)
        XCTAssertEqual(ControlPolicy.classify("unit/server-unit-user-fleet-server-status.timer/logs"), .sensitiveRead)
    }

    // MARK: - Recovery

    func testOnlyAProvenReporterFailureCarriesRecoveryAndItsNarrowRepair() throws {
        // Every case below is read with no allowlist at all, so the only thing that can prove
        // a stopped reporter is the reading named as the probe.
        func readings(_ status: Data, at statusAt: Date, probes: [(String, Data, Date)] = []) throws -> PublishedReadings {
            var readings = PublishedReadings()
            try readings.ingest(server("server-status", collectedAt: statusAt), payload: status, now: statusAt)
            for (source, payload, collectedAt) in probes {
                try readings.ingest(server(source, collectedAt: collectedAt), payload: payload, now: collectedAt)
            }
            return readings
        }
        let timer = #"{"unit":"fleet-server-status.timer","scope":"user","activeState":"active","subState":"waiting"}"#
        let stopped = #"{"unit":"fleet-server-status.timer","scope":"user","activeState":"inactive"}"#
        let failed = #"{"unit":"fleet-server-status.timer","scope":"user","activeState":"failed"}"#
        let bridge = #"{"unit":"afc-wa-bridge.service","scope":"system","activeState":"active"}"#
        let staleAt = time.addingTimeInterval(-60 * 60)
        let now = time
        func reporter(_ readings: PublishedReadings) -> ReadingRow? {
            readings.snapshot(at: now).units.first { $0.id.hasPrefix("server-unit-user-fleet-server-status") }
        }

        // An old report on its own proves nothing.
        let alone = try readings(report(at: staleAt, services: "\(timer),\(bridge)"), at: staleAt)
        XCTAssertNil(reporter(alone)?.recovery)
        XCTAssertEqual(alone.snapshot(at: now).server.line, "Server Report Out Of Date")
        XCTAssertTrue(alone.snapshot(at: now).units.allSatisfy { $0.recovery == nil && $0.controls.isEmpty })

        // The server answered through another producer, so its report stopped.
        let resource = #"{"contract":"muster-resource-status/1","generatedAt":"\#(timeText)","fields":[]}"#
        let proven = try readings(report(at: staleAt, services: "\(timer),\(bridge)"), at: staleAt,
                                  probes: [("resource-status", data(resource), now)])
        let row = try XCTUnwrap(reporter(proven))
        XCTAssertEqual(row.recovery, .reporterStopped)
        XCTAssertEqual(row.state, .attention)
        // Without an allowlist the reading says why and offers nothing.
        XCTAssertEqual(row.controls, [])
        // No other row is touched.
        let other = try XCTUnwrap(proven.snapshot(at: now).units.first { $0.id == "server-unit-system-afc-wa-bridge.service" })
        XCTAssertNil(other.recovery)
        XCTAssertEqual(other.state, .unavailable)

        // The same proof, with the allowlist the repair is read from.
        var withAllowlist = proven
        try withAllowlist.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
        let reporterRow = try XCTUnwrap(reporter(withAllowlist))
        XCTAssertEqual(reporterRow.recovery, .reporterStopped)
        XCTAssertEqual(reporterRow.state, .attention)
        XCTAssertEqual(reporterRow.controls.map(\.id), [
            "unit/server-unit-user-fleet-server-status.timer/restart",
            "unit/server-unit-user-fleet-server-status.timer/logs",
        ])
        XCTAssertEqual(reporterRow.controls.map(\.title), ["Restart Server Report Timer", "Read Logs"])
        for offer in reporterRow.controls { XCTAssertTrue(reporterRow.mayOffer(offer, at: now), offer.id) }
        // No other verb rides on the stopped reporter's row, and no other row is repaired.
        let untouched = try XCTUnwrap(withAllowlist.snapshot(at: now).units.first { $0.id == "server-unit-system-afc-wa-bridge.service" })
        XCTAssertNil(untouched.recovery)
        XCTAssertEqual(untouched.state, .unavailable)
        XCTAssertEqual(untouched.controls, [])

        // A current allowlist is itself the server answering.
        let allowlistOnly = try readings(report(at: staleAt, services: timer), at: staleAt)
        var withCurrentAllowlist = allowlistOnly
        try withCurrentAllowlist.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
        XCTAssertEqual(reporter(withCurrentAllowlist)?.recovery, .reporterStopped)

        // The Operator's own claim is not the server host answering, and a stale second
        // reading proves nothing.
        let operatorStatus = #"{"schema":1,"generated_at":"\#(timeText)","pause":{"paused":false}}"#
        let operatorOnly = try readings(report(at: staleAt, services: timer), at: staleAt,
                                        probes: [("eavesdropper-status", data(operatorStatus), now)])
        XCTAssertNil(reporter(operatorOnly)?.recovery)
        let staleProbe = try readings(report(at: staleAt, services: timer), at: staleAt,
                                      probes: [("resource-status", data(
                                        #"{"contract":"muster-resource-status/1","generatedAt":"\#(stamp(staleAt))","fields":[]}"#
                                      ), staleAt)])
        XCTAssertNil(reporter(staleProbe)?.recovery)

        // A report dated ahead of the phone's clock is a clock problem, not a stopped reporter.
        let future = time.addingTimeInterval(60 * 60)
        let futureReport = try readings(report(at: future, services: timer), at: future,
                                        probes: [("resource-status", data(resource), now)])
        XCTAssertNil(reporter(futureReport)?.recovery)

        // The current report itself can prove it: its own timer reads stopped or failed.
        for state in [stopped, failed] {
            let direct = try readings(report(services: "\(state),\(bridge)"), at: time)
            var directWithAllowlist = direct
            try directWithAllowlist.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
            let directRow = try XCTUnwrap(reporter(directWithAllowlist))
            XCTAssertEqual(directRow.recovery, .reporterStopped)
            XCTAssertEqual(directRow.controls.map(\.id), [
                "unit/server-unit-user-fleet-server-status.timer/restart",
                "unit/server-unit-user-fleet-server-status.timer/logs",
            ])
            XCTAssertEqual(directWithAllowlist.snapshot(at: now).units
                .first { $0.id == "server-unit-system-afc-wa-bridge.service" }?.controls.map(\.id), [
                "unit/server-unit-system-afc-wa-bridge.service/restart",
                "unit/server-unit-system-afc-wa-bridge.service/logs",
            ])
        }
        let current = try readings(report(services: "\(timer),\(bridge)"), at: time)
        XCTAssertNil(reporter(current)?.recovery)

        // A report with no row for its own timer has nothing to carry the recovery.
        let without = try readings(report(at: staleAt, services: bridge), at: staleAt,
                                   probes: [("resource-status", data(resource), now)])
        XCTAssertTrue(without.snapshot(at: now).units.allSatisfy { $0.recovery == nil })
    }

    func testTheNarrowRepairNeedsTheAllowlistAndAReporterTheAllowlistCanRestart() throws {
        let staleAt = time.addingTimeInterval(-60 * 60)
        func resource(at collectedAt: Date) -> Data {
            data(#"{"contract":"muster-resource-status/1","generatedAt":"\#(stamp(collectedAt))","fields":[]}"#)
        }
        func snapshot(_ allowlist: String?, now: Date) throws -> ReadingRow {
            var readings = PublishedReadings()
            try readings.ingest(server("server-status", collectedAt: staleAt), payload: report(
                at: staleAt, services: #"{"unit":"fleet-server-status.timer","scope":"user","activeState":"active"}"#
            ), now: staleAt)
            try readings.ingest(server("resource-status", collectedAt: now), payload: resource(at: now), now: now)
            if let allowlist {
                try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
            }
            return try XCTUnwrap(readings.snapshot(at: now).units.first)
        }
        // Proven, and the allowlist names the timer with every verb.
        let full = try snapshot(allowlist, now: time)
        XCTAssertEqual(full.recovery, .reporterStopped)
        XCTAssertEqual(full.controls.map(\.id).count, 2)
        for offer in full.controls { XCTAssertTrue(full.mayOffer(offer, at: time)) }

        // Proven, and the allowlist names the timer without Restart: its logs are still its repair.
        let logsOnly = try snapshot("""
        {"schemaVersion":1,"server":{"units":[{"unit":"fleet-server-status.timer","scope":"user","actions":["start","stop"]}]}}
        """, now: time)
        XCTAssertEqual(logsOnly.recovery, .reporterStopped)
        XCTAssertEqual(logsOnly.controls.map(\.id), ["unit/server-unit-user-fleet-server-status.timer/logs"])

        // Proven, and the allowlist names some other scope for the timer: nothing is offered.
        let otherScope = try snapshot("""
        {"schemaVersion":1,"server":{"units":[{"unit":"fleet-server-status.timer","scope":"system","actions":["start","stop","restart"]}]}}
        """, now: time)
        XCTAssertEqual(otherScope.recovery, .reporterStopped)
        XCTAssertEqual(otherScope.controls, [])

        // Proven, and no allowlist at all: the reading still says why, and offers nothing.
        let none = try snapshot(nil, now: time)
        XCTAssertEqual(none.recovery, .reporterStopped)
        XCTAssertEqual(none.controls, [])

        // Proven, and the allowlist is past its window.
        let aged = try snapshot(allowlist, now: time.addingTimeInterval(45 * 60 + 1))
        XCTAssertEqual(aged.recovery, .reporterStopped)
        XCTAssertEqual(aged.controls, [])
    }

    func testTheFixtureRuleAndTheLiveRuleAgreeOnTheStoppedReporter() {
        // The fixture's row keeps its own ids; the published row names itself.
        let control = ControlPolicy.offer(id: "unit/unit-status/restart", title: "Repair", place: "Server", risk: "Test")
        var row = ReadingRow(id: "unit-status", title: "Timer", detail: "Last time", state: .healthy,
                             source: "Server", controls: [control])
        row.recovery = .reporterStopped
        XCTAssertTrue(row.mayOffer(control, at: Date()))
        let live = ControlPolicy.offer(id: "unit/server-unit-user-fleet-server-status.timer/restart",
                                       title: "Repair", place: "Server", risk: "Test")
        var published = ReadingRow(id: "server-unit-user-fleet-server-status.timer", title: "Timer",
                                   detail: "Last time", state: .healthy, source: "Server", controls: [live])
        published.recovery = .reporterStopped
        XCTAssertTrue(published.mayOffer(live, at: Date()))
        let start = ControlPolicy.offer(id: "unit/server-unit-user-fleet-server-status.timer/start",
                                        title: "Start", place: "Server", risk: "Test")
        published.controls = [live, start]
        XCTAssertFalse(published.mayOffer(start, at: Date()))
        let neighbour = ControlPolicy.offer(id: "unit/server-unit-user-other.timer/restart",
                                            title: "Repair", place: "Server", risk: "Test")
        published.controls = [live, neighbour]
        XCTAssertFalse(published.mayOffer(neighbour, at: Date()))
    }

    // MARK: - Server Updates

    func testServerUpdatesComeOnlyFromWhatTheReportAndTheAllowlistCarry() throws {
        func snapshot(_ status: Data, at statusAt: Date, allowlist: String? = nil, now: Date? = nil) throws -> [ReadingRow] {
            var readings = PublishedReadings()
            try readings.ingest(server("server-status", collectedAt: statusAt), payload: status, now: statusAt)
            if let allowlist {
                try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)
            }
            return readings.snapshot(at: now ?? time).updates
        }
        let unit = #"{"unit":"fleet-cli-git-update.service","scope":"system","activeState":"inactive"}"#

        // The allowlist names the planned update and the report says nothing about it.
        XCTAssertTrue(try snapshot(report(services: ""), at: time, allowlist: allowlist).isEmpty)
        // The report carries the unit and no allowlist names it as an update.
        XCTAssertTrue(try snapshot(report(services: unit), at: time).isEmpty)
        XCTAssertTrue(try snapshot(report(services: unit), at: time, allowlist: #"{"schemaVersion":1}"#).isEmpty)

        let idle = try snapshot(report(services: unit), at: time, allowlist: allowlist)
        XCTAssertEqual(idle.count, 1)
        XCTAssertEqual(idle.first?.id, "server-update-fleet-cli")
        XCTAssertEqual(idle.first?.title, "fleet-cli")
        XCTAssertEqual(idle.first?.detail, "Idle")
        XCTAssertEqual(idle.first?.state, .healthy)
        XCTAssertEqual(idle.first?.source, "Reported by the server")
        XCTAssertEqual(idle.first?.evidence.map(\.label), ["Unit", "Scope"])
        XCTAssertEqual(idle.first?.evidence.map(\.value), ["fleet-cli-git-update.service", "system"])
        XCTAssertEqual(idle.first?.controls.map(\.id), ["update/server-update-fleet-cli"])
        XCTAssertEqual(idle.first?.controls.map(\.kind), [.serverChange])
        XCTAssertEqual(idle.first?.controls.map(\.title), ["Run Update"])
        XCTAssertEqual(idle.first?.controls.map(\.needsSecondTap), [false])

        // A busy update is not offered, and a failed one reads as needing attention.
        let busy = try snapshot(report(services: unit.replacingOccurrences(
            of: "\"inactive\"", with: "\"active\""
        )), at: time, allowlist: allowlist)
        XCTAssertEqual(busy.first?.detail, "Update Running")
        XCTAssertEqual(busy.first?.controls, [])
        let failed = try snapshot(report(services: unit.replacingOccurrences(
            of: "\"inactive\"", with: "\"failed\""
        )), at: time, allowlist: allowlist)
        XCTAssertEqual(failed.first?.state, .attention)
        XCTAssertEqual(failed.first?.controls.map(\.id), ["update/server-update-fleet-cli"])
        let unknown = try snapshot(report(services: unit.replacingOccurrences(
            of: "\"inactive\"", with: "\"weird\""
        )), at: time, allowlist: allowlist)
        XCTAssertEqual(unknown.first?.state, .unavailable)
        XCTAssertEqual(unknown.first?.controls, [])

        // A report past its window never offers an update.
        let staleAt = time.addingTimeInterval(-60 * 60)
        let stale = try snapshot(report(at: staleAt, services: unit), at: staleAt, allowlist: allowlist)
        XCTAssertEqual(stale.first?.state, .unavailable)
        XCTAssertEqual(stale.first?.controls, [])

        // The unit in another scope is not the update the allowlist names.
        let otherScope = try snapshot(report(services: unit.replacingOccurrences(
            of: "\"system\"", with: "\"user\""
        )), at: time, allowlist: allowlist)
        XCTAssertTrue(otherScope.isEmpty)

        // A system-scope update the helper has no approved route for is shown and not offered.
        let otherRoute = #"{"schemaVersion":1,"server":{"updates":[{"name":"other-cli","unit":"other-cli-update.service","scope":"system"}]}}"#
        let unapproved = try snapshot(report(services: unit.replacingOccurrences(
            of: "fleet-cli-git-update", with: "other-cli-update"
        )), at: time, allowlist: otherRoute)
        XCTAssertEqual(unapproved.map(\.id), ["server-update-other-cli"])
        XCTAssertEqual(unapproved.first?.controls, [])
        // The same route in the user scope is the helper's own systemctl start.
        let userRoute = try snapshot(report(services: unit.replacingOccurrences(
            of: "fleet-cli-git-update", with: "other-cli-update"
        ).replacingOccurrences(of: "\"system\"", with: "\"user\"")), at: time, allowlist: otherRoute
            .replacingOccurrences(of: "\"system\"", with: "\"user\""))
        XCTAssertEqual(userRoute.first?.controls.map(\.id), ["update/server-update-other-cli"])
    }

    // MARK: - About

    func testAboutTellsConnectedFromNotConnected() throws {
        XCTAssertTrue(PublishedReadings().snapshot(at: time).about.isEmpty)
        var readings = PublishedReadings()
        try readings.ingest(server("server-status"), payload: report(services: ""), now: time)
        try readings.ingest(mac("worker-health"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","workers":[{"name":"fixture-relay","state":"ok","detail":"Healthy"}]}
        """), now: time)

        let current = readings.snapshot(at: time).about
        XCTAssertEqual(current.map(\.id), ["about-connection"])
        XCTAssertEqual(current.first?.title, "Connection")
        XCTAssertEqual(current.first?.detail, "Connected.\u{00A0} The Mac and the server have reported.")
        XCTAssertEqual(current.first?.state, .healthy)
        XCTAssertEqual(current.first?.source, "This phone")
        XCTAssertEqual(current.first?.evidence.map(\.value), ["1 reading", "1 reading"])

        let stale = readings.snapshot(at: time.addingTimeInterval(6 * 3_600 + 1)).about
        XCTAssertEqual(stale.first?.state, .unavailable)
        XCTAssertEqual(stale.first?.detail, "Connected.\u{00A0} No reading is current.")
    }

    func testBuildIdentityAndHeartbeatReadingsProjectIntoAbout() throws {
        let commit = String(repeating: "a1b2c3d4", count: 5)
        let checkoutCommit = String(repeating: "f5e6d7c8", count: 5)
        var readings = PublishedReadings()
        try readings.ingest(mac("build-identity"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","product":"Muster","version":"0.1.0","build":"202611051530",
         "commit":"\(commit)","commitAt":"2026-11-05T15:30:00Z","channel":"release",
         "checkout":{"root":"$CHECKOUT/Fixture-Checkout","commit":"\(checkoutCommit)","branch":"main"},
         "contract":"muster-reading/1","privatePath":"/Users/NEVER_SHOW"}
        """), now: time)
        try readings.ingest(server("build-identity"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","product":"muster-pub","version":"1.2.3"}
        """), now: time)
        try readings.ingest(mac("heartbeat"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","publisher":"muster-mac",
         "helperTrustListVersion":null,"finalRefusals":[],"at":"\(timeText)"}
        """), now: time)
        try readings.ingest(server("heartbeat"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","publisher":"muster-pub","trustListVersion":3,
         "trustListSHA256":"\(String(repeating: "ab", count: 32))","signedByCurrentKey":true,"closed":false,
         "helperTrustListVersion":3,"finalRefusals":[],"at":"\(timeText)"}
        """), now: time)

        let about = readings.snapshot(at: time).about
        XCTAssertEqual(about.map(\.id), [
            "about-connection", "mac-about-build", "mac-about-heartbeat",
            "server-about-build", "server-about-heartbeat",
        ])
        let build = try XCTUnwrap(about.first { $0.id == "mac-about-build" })
        XCTAssertEqual(build.title, "Muster Build")
        XCTAssertEqual(build.detail, "Muster 0.1.0, Build 202611051530, Commit a1b2c3d")
        XCTAssertEqual(Array(build.evidence.map(\.value).prefix(4)), ["Muster", "0.1.0", "202611051530", commit])
        XCTAssertEqual(build.source, "Reported by the Mac")
        XCTAssertEqual(build.evidence.map(\.label), [
            "Product", "Version", "Build", "Commit", "Committed", "Source", "Checkout", "Contract",
        ])
        XCTAssertEqual(build.evidence.map(\.value).last(where: { $0.contains(" at ") }), "Fixture-Checkout at f5e6d7c on main")
        XCTAssertEqual(build.state, .healthy)

        let bridge = try XCTUnwrap(about.first { $0.id == "mac-about-heartbeat" })
        XCTAssertEqual(bridge.title, "Bridge")
        XCTAssertEqual(bridge.detail, "The Mac's bridge last reported Dec 19, 2026 6:00 AM.")
        XCTAssertEqual(bridge.evidence.map(\.value), ["muster-mac", "None", "Dec 19, 2026 6:00 AM"])

        let serverBuild = try XCTUnwrap(about.first { $0.id == "server-about-build" })
        XCTAssertEqual(serverBuild.title, "Server Build")
        XCTAssertEqual(serverBuild.detail, "muster-pub 1.2.3")

        let heartbeat = try XCTUnwrap(about.first { $0.id == "server-about-heartbeat" })
        XCTAssertEqual(heartbeat.title, "Server Publisher")
        XCTAssertEqual(heartbeat.detail, "The server's publisher last reported Dec 19, 2026 6:00 AM.")
        XCTAssertEqual(heartbeat.evidence.map(\.label), [
            "Publisher", "Trust List Version", "Trust List Hash", "Signed By Current Key", "Closed",
            "Helper Trust List Version", "Acknowledged",
        ])
        XCTAssertEqual(heartbeat.evidence.map(\.value).suffix(4), ["Yes", "No", "3", "Dec 19, 2026 6:00 AM"])

        // A heartbeat past its five minutes, and an identity past its window, read as not current.
        let later = readings.snapshot(at: time.addingTimeInterval(6 * 60)).about
        XCTAssertEqual(later.first { $0.id == "mac-about-heartbeat" }?.state, .unavailable)
        XCTAssertEqual(later.first { $0.id == "server-about-heartbeat" }?.state, .unavailable)
        XCTAssertEqual(later.first { $0.id == "mac-about-build" }?.state, .healthy)
        XCTAssertEqual(readings.snapshot(at: time.addingTimeInterval(6 * 3_600 + 1)).about
            .first { $0.id == "mac-about-build" }?.state, .unavailable)

        let dump = String(reflecting: readings.snapshot(at: time))
        // A rooted checkout name shows only its folder, and a field this projection does not
        // name never reaches the snapshot.
        for excluded in ["NEVER_SHOW", "$CHECKOUT", "/Users", checkoutCommit] {
            XCTAssertFalse(dump.contains(excluded), excluded)
        }
    }

    func testAnIdentityOrHeartbeatFieldThatIsNotItsShapeRefusesTheReading() throws {
        let invalid: [(String, String, PublishedReadingError)] = [
            ("build-identity", #"{"schemaVersion":2,"generatedAt":"\#(timeText)"}"#, .unsupported),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"2026-12-19T12:01:00Z"}"#, .invalidTimestamp),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","commit":"ABC1234"}"#, .invalidField("build-identity.commit")),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","version":"0.1.0/beta"}"#, .invalidField("build-identity.version")),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","channel":"nightly"}"#, .invalidField("build-identity.channel")),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","commitAt":"2026-12-19T12:01:00Z"}"#, .invalidField("build-identity.commitAt")),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","checkout":{"root":"/Users/jay/Code"}}"#, .invalidField("build-identity.checkout.root")),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","checkout":{"root":"~/Code/../x"}}"#, .invalidField("build-identity.checkout.root")),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","checkout":{"root":"~"}}"#, .invalidField("build-identity.checkout.root")),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","contract":"/etc/muster/1"}"#, .invalidField("build-identity.contract")),
            ("build-identity", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","contract":"muster-reading/01"}"#, .invalidField("build-identity.contract")),
            ("heartbeat", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","publisher":"muster pub","helperTrustListVersion":null,"finalRefusals":[],"at":"\#(timeText)"}"#, .invalidField("heartbeat.publisher")),
            ("heartbeat", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","trustListSHA256":"abc","helperTrustListVersion":null,"finalRefusals":[],"at":"\#(timeText)"}"#, .invalidField("heartbeat.trustListSHA256")),
            ("heartbeat", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","trustListVersion":-1,"helperTrustListVersion":null,"finalRefusals":[],"at":"\#(timeText)"}"#, .malformedProjection),
            ("heartbeat", #"{"schemaVersion":1,"generatedAt":"\#(timeText)","closed":"no","helperTrustListVersion":null,"finalRefusals":[],"at":"\#(timeText)"}"#, .malformedProjection),
        ]
        for (source, payload, expected) in invalid {
            var readings = PublishedReadings()
            XCTAssertThrowsError(try readings.ingest(server(source), payload: data(payload), now: time), payload) {
                XCTAssertEqual($0 as? PublishedReadingError, expected)
            }
            XCTAssertEqual(readings.snapshot(at: time), .disconnected)
        }
        XCTAssertEqual(PublishedReadings.freshnessWindow(host: "server", source: "heartbeat"), 5 * 60)
        XCTAssertEqual(PublishedReadings.freshnessWindow(host: "mac", source: "heartbeat"), 5 * 60)
        XCTAssertEqual(PublishedReadings.freshnessWindow(host: "mac", source: "build-identity"), 6 * 3_600)
    }

    func testProjectedControlsCarryNoPathContainerNameOrCredential() throws {
        var readings = PublishedReadings()
        try readings.ingest(server("server-status"), payload: report(services: """
        {"unit":"afc-wa-bridge.service","scope":"system","activeState":"failed","description":"/private/NEVER_SHOW"},
        {"unit":"fleet-server-status.timer","scope":"user","activeState":"active"}
        """, coolify: """
        {"uuid":"abc123def456","name":"Muster Hub","state":"running","image":"registry/NEVER_IMAGE","container":"NEVER_CONTAINER"},
        {"uuid":"postgres","name":"postgres","state":"running"}
        """), now: time)
        try readings.ingest(mac("mac-agents"), payload: data("""
        {"schemaVersion":1,"generatedAt":"\(timeText)","agents":[
          {"label":"com.jay.code-main-keeper","state":"running","installed":true,"drifted":false},
          {"label":"com.jay.unlisted-agent","state":"running","installed":true,"drifted":false}
        ]}
        """), now: time)
        try readings.ingest(server("ops-allowlist"), payload: data(allowlist), now: time)

        let snapshot = readings.snapshot(at: time)
        let offers = snapshot.allOffers
        XCTAssertEqual(offers.map(\.id), [
            "agent/mac-agent-com.jay.code-main-keeper/stop",
            "agent/mac-agent-com.jay.code-main-keeper/restart",
            "unlisted/agent/mac-agent-com.jay.unlisted-agent",
            "unit/server-unit-system-afc-wa-bridge.service/restart",
            "unit/server-unit-system-afc-wa-bridge.service/logs",
            "unit/server-unit-user-fleet-server-status.timer/start",
            "unit/server-unit-user-fleet-server-status.timer/stop",
            "unit/server-unit-user-fleet-server-status.timer/logs",
        ])
        XCTAssertTrue(offers.filter { !$0.id.hasPrefix("unlisted/") }.allSatisfy(\.canRun))
        XCTAssertEqual(offers.filter { $0.id.hasPrefix("unlisted/") }.map(\.kind),
                       [.notRemote(reason: ControlPolicy.unlistedAgentReason)])
        for offer in offers {
            for text in [offer.id, offer.title, offer.place, offer.risk] {
                for token in ["~/", "$", "..", "NEVER_", "\\", "/private", "registry"] {
                    XCTAssertFalse(text.contains(token), "\(token) in \(text)")
                }
            }
            // A control id names its own row and nothing else.
            XCTAssertEqual(ControlPolicy.classify(offer.id), offer.kind)
        }
        let dump = String(reflecting: snapshot)
        for excluded in ["NEVER_SHOW", "NEVER_IMAGE", "NEVER_CONTAINER", "/private"] {
            XCTAssertFalse(dump.contains(excluded), excluded)
        }
        // The one uuid a row may carry is the one its own row id already held, and
        // nothing else repeats it.
        XCTAssertEqual(dump.components(separatedBy: "abc123def456").count - 1, 1)
    }

    func testHeartbeatWithoutItsAcknowledgementFieldsIsRefused() {
        var readings = PublishedReadings()
        let incomplete = #"{"schemaVersion":1,"generatedAt":"\#(timeText)","publisher":"muster-pub"}"#
        XCTAssertThrowsError(try readings.ingest(server("heartbeat"), payload: data(incomplete), now: time)) { error in
            XCTAssertEqual(error as? PublishedReadingError, .invalidField("heartbeat.acknowledgement"))
        }
        let refused = #"{"schemaVersion":1,"generatedAt":"\#(timeText)","publisher":"muster-pub","helperTrustListVersion":null,"finalRefusals":["x"],"at":"\#(timeText)"}"#
        XCTAssertThrowsError(try readings.ingest(server("heartbeat"), payload: data(refused), now: time)) { error in
            XCTAssertEqual(error as? PublishedReadingError, .invalidField("heartbeat.finalRefusals"))
        }
    }

    func testOversizedNestedAllowlistActionsAreRefused() {
        var readings = PublishedReadings()
        let actions = Array(repeating: "\"start\"", count: 129).joined(separator: ",")
        let payload = #"{"schemaVersion":1,"server":{"units":[{"unit":"fleet-server-status.timer","scope":"user","actions":[\#(actions)]}]}}"#
        XCTAssertThrowsError(try readings.ingest(server("ops-allowlist"), payload: data(payload), now: time)) { error in
            XCTAssertEqual(error as? PublishedReadingError, .invalidField("ops-allowlist.server.units.actions"))
        }
    }

    // MARK: - Fixtures

    private func data(_ json: String) -> Data { Data(json.utf8) }

    private func stamp(_ date: Date) -> String { ISO8601DateFormatter().string(from: date) }

    private func report(at collectedAt: Date? = nil, services: String, coolify: String = "") -> Data {
        data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(stamp(collectedAt ?? time))",
         "services":[\(services)],"coolify":[\(coolify)]}
        """)
    }

    private func server(_ source: String, collectedAt: Date? = nil) -> PublishedReadingMetadata {
        PublishedReadingMetadata(host: "server", source: source, schema: 1,
                                 collectedAt: collectedAt ?? time, publishedAt: collectedAt ?? time)
    }

    private func mac(_ source: String, collectedAt: Date? = nil) -> PublishedReadingMetadata {
        PublishedReadingMetadata(host: "mac", source: source, schema: 1,
                                 collectedAt: collectedAt ?? time, publishedAt: collectedAt ?? time)
    }
}
