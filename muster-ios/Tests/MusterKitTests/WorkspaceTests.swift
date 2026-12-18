import Foundation
import MusterKit
import XCTest

final class WorkspaceTests: XCTestCase {
    func testEveryMacDestinationMatchesTheVersionedWorkflowInventory() throws {
        struct Inventory: Decodable {
            struct Entry: Decodable {
                let id, title, host, input, task, permission, proof: String
            }
            let version: Int
            let panels: [Entry]
        }
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let url = root.appendingPathComponent("muster/Muster/Model/MusterNavigation.swift")
        let mac = try String(contentsOf: url, encoding: .utf8)
        let content = try Data(contentsOf: root.appendingPathComponent("docs/muster-ios/workflows.json"))
        let inventory = try JSONDecoder().decode(Inventory.self, from: content)
        XCTAssertEqual(inventory.version, 1)
        let definition = try XCTUnwrap(mac.components(separatedBy: "enum MusterDestination:").dropFirst().first)
        let cases = definition.components(separatedBy: "var id:").first!.split(separator: "\n").compactMap { line -> String? in
            let words = line.split(whereSeparator: \.isWhitespace)
            guard words.first == "case", words.count >= 2 else { return nil }
            return String(words[1]).replacingOccurrences(of: "`", with: "")
        }
        XCTAssertEqual(cases, PhoneDestination.allCases.map(\.rawValue))
        XCTAssertEqual(cases, inventory.panels.map(\.id))
        let titles = try XCTUnwrap(definition.components(separatedBy: "var title: String").dropFirst().first)
            .components(separatedBy: "var systemImage").first!
        for (panel, task) in zip(PhoneDestination.allCases, inventory.panels) {
            XCTAssertTrue(titles.contains("case .\(panel.id): return \"\(panel.title)\""), panel.id)
            XCTAssertEqual(task.title, panel.title)
            XCTAssertTrue([task.host, task.input, task.task, task.permission, task.proof].allSatisfy { !$0.isEmpty })
        }
    }

    func testControlPolicyRejectsUnrecognizedVerbsAndMalformedTargets() {
        for id in ["listener/pause-everything", "refresh-any", "service/a/erase", "agent//start",
                   "unit/../../logs", "unit/a/logs/extra", "resource/not-allowed", "unknown/a/logs"] {
            guard case .notRemote = ControlPolicy.classify(id) else { return XCTFail(id) }
        }
        XCTAssertTrue(CompanionSnapshot.disconnected.search("wake").contains { $0.panel == .operator })
    }

    func testAgeAloneCannotAuthorizeARepairOrAnUnknownHost() {
        let control = ControlPolicy.offer(id: "unit/unit-status/restart", title: "Repair", place: "Server", risk: "Test")
        var row = ReadingRow(id: "unit-status", title: "Timer", detail: "Last time", state: .healthy,
                             source: "Server", controls: [control])
        let now = Date()
        row.observation = ObservationStamp(collectedAt: now.addingTimeInterval(-2701), validFor: 2700, generation: "1")
        XCTAssertFalse(row.mayOffer(control, at: now))
        XCTAssertEqual(row.displayState(at: now), .unavailable)
        for cause in [ReportRecovery.copyStale, .unreachable, .waitingForReport] {
            row.recovery = cause
            XCTAssertFalse(row.mayOffer(control, at: now))
        }
        row.recovery = .reporterStopped
        XCTAssertTrue(row.mayOffer(control, at: now))
        var reports = CompanionSnapshot.disconnected
        reports.connection = .reported
        reports.units = [row]
        XCTAssertThrowsError(try CompanionEngine.plan(offer: control, snapshot: reports, inFlight: false).get())
    }

    #if DEBUG
    func testServerRefreshCannotEraseTheStoppedReporterOrRefreshAnotherSource() throws {
        var before = CompanionSnapshot.fixture
        let date = Date()
        before.units[1].observation = ObservationStamp(collectedAt: date.addingTimeInterval(-3600), validFor: 2700, generation: "old")
        let refresh = try XCTUnwrap(before.overviewOffers.first { $0.id == "refresh-server" })
        let plan = try CompanionEngine.plan(offer: refresh, snapshot: before, inFlight: false).get()
        var spent: Set<String> = []
        let approval = Approval(offerID: plan.offerID, planHash: plan.planHash, host: plan.host, nonce: "refresh", deviceID: "device")
        let (after, _) = CompanionEngine.apply(approval: approval, plan: plan, snapshot: before, spent: &spent)
        XCTAssertEqual(before.services, after.services)
        XCTAssertEqual(after.units[0], before.units[0])
        XCTAssertTrue(after.units[1].observation?.isCurrent(at: Date()) == true)
        let restart = try XCTUnwrap(after.units[0].controls.first { $0.id.hasSuffix("/restart") })
        let logs = try XCTUnwrap(after.units[0].controls.first { $0.id.hasSuffix("/logs") })
        XCTAssertTrue(after.units[0].mayOffer(logs, at: Date()))
        var healthy = after.units[0]
        healthy.recovery = nil
        healthy.state = .healthy
        healthy.observation = after.units[1].observation
        XCTAssertFalse(healthy.mayOffer(restart, at: Date()))
    }

    func testCPUWeightRequiresRangeAndApprovalForTheExactValue() throws {
        let snapshot = CompanionSnapshot.fixture
        let offer = try XCTUnwrap(snapshot.resources.first?.controls.first)
        func plan(_ weight: Int) throws -> ActionPlan {
            try CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: false, cpuWeight: weight).get()
        }
        XCTAssertThrowsError(try plan(0))
        XCTAssertThrowsError(try plan(10_001))
        let first = try plan(250), second = try plan(350)
        XCTAssertEqual(first.target, "CPU Weight")
        XCTAssertEqual(first.currentValue, snapshot.resources.first?.detail)
        XCTAssertEqual(first.appliesTo, "2 worker jobs")
        XCTAssertTrue(first.steps.contains("Unit • Relative weight"))
        XCTAssertNotEqual(first.target, "Relative weight")
        XCTAssertNotEqual(first.planHash, second.planHash)
        let approval = Approval(offerID: first.offerID, planHash: first.planHash, host: first.host,
                                nonce: "weight-review", deviceID: "device")
        var spent: Set<String> = []
        let (refused, outcome) = CompanionEngine.apply(approval: approval, plan: second, snapshot: snapshot, spent: &spent)
        guard case .refused = outcome else { return XCTFail("The approval must remain bound to the reviewed weight") }
        XCTAssertEqual(refused.history.count, snapshot.history.count + 1)
        XCTAssertEqual(refused.history.first?.state, .attention)
        var readings = refused
        readings.history = snapshot.history
        XCTAssertEqual(readings, snapshot)
        let (applied, _) = CompanionEngine.apply(approval: approval, plan: first, snapshot: refused, spent: &spent)
        XCTAssertEqual(applied.resources.first?.detail, "Fixture value 250")
    }

    func testReviewFieldsDoNotInterpretFormattedStepsAsActionTargets() throws {
        var snapshot = CompanionSnapshot.fixture
        let restart = try XCTUnwrap(snapshot.units[0].controls.first { $0.id == "unit/unit-status/restart" })
        let timer = try CompanionEngine.plan(offer: restart, snapshot: snapshot, inFlight: false).get()
        XCTAssertEqual(timer.target, "fleet-server-status.timer")
        XCTAssertEqual(timer.scope, "User")
        let weight = try XCTUnwrap(snapshot.resources[0].controls.first)
        snapshot.resources[0].evidence.insert(EvidenceField("Unit", "system.timer • wrong target"), at: 0)
        let resource = try CompanionEngine.plan(offer: weight, snapshot: snapshot, inFlight: false, cpuWeight: 130).get()
        XCTAssertEqual(resource.target, "CPU Weight")
        XCTAssertNil(resource.scope)
        let resume = try XCTUnwrap(snapshot.allOffers.first { $0.id == "listener/resume" })
        snapshot.operatorPaused = true
        let operatorPlan = try CompanionEngine.plan(offer: resume, snapshot: snapshot, inFlight: false).get()
        XCTAssertEqual(operatorPlan.target, "Operator")
        XCTAssertEqual(operatorPlan.scope, "All paused Operator work")
        XCTAssertFalse(operatorPlan.steps.contains { $0.hasPrefix("Unaffected • ") })
    }

    func testSearchUsesRealKeysAndNeverActs() throws {
        let snapshot = CompanionSnapshot.fixture
        let hit = try XCTUnwrap(snapshot.search("restart reporting").first)
        XCTAssertEqual(hit.panel, .serverStatus)
        XCTAssertEqual(hit.rowID, "unit-status")
        XCTAssertEqual(snapshot.search("fleet-server-status.timer").first?.rowID, hit.rowID)
        XCTAssertNil(snapshot.reading(ReadingKey(.macAgents, "unit-status")))
        XCTAssertEqual(snapshot.incidents(at: Date()).first?.id, "serverStatus/unit-status")
        XCTAssertTrue(snapshot.incidents(at: Date()).contains { $0.id == "serverStatus/unit-app" })
        let refresh = try XCTUnwrap(snapshot.overviewOffers.first { $0.id == "refresh-server" })
        XCTAssertEqual(try CompanionEngine.plan(offer: refresh, snapshot: snapshot, inFlight: false).get().host, "server")
    }

    func testRefusesChangedGenerationChangedRiskDuplicateOrMissingTarget() throws {
        var snapshot = CompanionSnapshot.fixture
        let row = try XCTUnwrap(snapshot.units.first)
        let offer = try XCTUnwrap(row.controls.first)
        let plan = try CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: false).get()
        var spent: Set<String> = []
        let approval = Approval(offerID: plan.offerID, planHash: plan.planHash, host: plan.host, nonce: "demo", deviceID: "device")
        snapshot.units[0].observation = ObservationStamp(collectedAt: Date(), validFor: 2700, generation: "206")
        let outcome = CompanionEngine.apply(approval: approval, plan: plan, snapshot: snapshot, spent: &spent)
        guard case .refused = outcome.1 else { return XCTFail("Must replan after a generation change") }
        XCTAssertTrue(spent.isEmpty)
        let edited = ControlPolicy.offer(id: offer.id, title: offer.title, place: offer.place, risk: "Different")
        XCTAssertThrowsError(try CompanionEngine.plan(offer: edited, snapshot: snapshot, inFlight: false).get())
        snapshot.units.append(row)
        XCTAssertThrowsError(try CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: false).get())
        snapshot.units = []
        XCTAssertThrowsError(try CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: false).get())
    }
    #endif
}
