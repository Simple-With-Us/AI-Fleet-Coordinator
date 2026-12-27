import MusterKit
import XCTest

final class CompanionTests: XCTestCase {
    func testMacPanelNamesAreAllPresent() {
        let raw = PhoneDestination.allCases.map(\.rawValue)
        XCTAssertEqual(raw, [
            "overview", "services", "macAgents", "complianceGrid", "driftHistory", "seatDetail",
            "serverStatus", "operator", "serverResourceLimits", "serverUpdates", "appsAndWork",
            "seats", "controls", "hosts", "appProcesses", "virtualMachines", "bearers",
            "actionHistory",
        ])
        XCTAssertEqual(Set(PhoneDestination.allCases.map(\.title)).count, PhoneDestination.allCases.count)
    }

    func testTabsCoverEveryPanelExceptOverviewAndHistory() {
        XCTAssertEqual([PhoneTab.mac, .server, .fleet].map(\.title), [
            "The Mac", "The Server", "Across The Fleet",
        ])
        let listed = PhoneTab.allCases.flatMap { PhoneDestination.listed(in: $0) }
        XCTAssertEqual(Set(listed.map(\.rawValue)).count, listed.count)
        XCTAssertFalse(listed.contains(.overview))
        XCTAssertFalse(listed.contains(.actionHistory))
        XCTAssertEqual(PhoneDestination.actionHistory.tab, .actions)
        XCTAssertEqual(listed.count, 16)
    }

    func testDisconnectedPlansNothing() {
        let offer = ControlPolicy.offer(
            id: "unit/demo/stop", title: "Stop Demo", place: "On The Server", risk: "Test"
        )
        let plan = CompanionEngine.plan(offer: offer, snapshot: .disconnected, inFlight: false)
        guard case .failure(let reason) = plan else {
            return XCTFail("A disconnected phone must not plan")
        }
        XCTAssertEqual(reason.message, CompanionEngine.noBridge)
    }

    func testPolicyKeepsMacOnlyActionsOffThePhone() {
        XCTAssertFalse(ControlPolicy.offer(id: "bearer/a/rotate", title: "Rotate", place: "On The Mac", risk: "x").canRun)
        XCTAssertFalse(ControlPolicy.offer(id: "knob/a/set", title: "Set", place: "Across The Fleet", risk: "x").canRun)
        XCTAssertFalse(ControlPolicy.offer(id: "agent/hog-hunter/stop", title: "Stop", place: "On The Mac", risk: "x").canRun)
        XCTAssertFalse(ControlPolicy.offer(id: "grid/a/fix", title: "Fix", place: "On The Mac", risk: "x").canRun)
        XCTAssertFalse(ControlPolicy.offer(id: "test-wake/a", title: "Test Wake", place: "On The Server", risk: "x").canRun)
        XCTAssertFalse(ControlPolicy.offer(id: "history/clear", title: "Clear History", place: "On The Mac", risk: "x").canRun)
        XCTAssertTrue(ControlPolicy.offer(id: "unit/a/stop", title: "Stop", place: "On The Server", risk: "x").needsSecondTap)
        XCTAssertTrue(ControlPolicy.offer(id: "redeploy/a", title: "Redeploy", place: "On The Server", risk: "x").needsSecondTap)
        XCTAssertFalse(ControlPolicy.offer(id: "unit/a/start", title: "Start", place: "On The Server", risk: "x").needsSecondTap)
        XCTAssertEqual(ControlPolicy.classify("unit/a/logs"), .sensitiveRead)
        XCTAssertEqual(ControlPolicy.classify("listener/pause-wakes"), .listenerChange)
    }

    func testApprovalMustMatchThePlanAndCannotReplay() {
        let offer = ControlPolicy.offer(
            id: "unit/unit-app/stop", title: "Stop Sample App Unit", place: "On The Server", risk: "Fixture"
        )
        var snapshot = pairedEmpty()
        snapshot.units = [ReadingRow(
            id: "unit-app", title: "Sample App Unit", detail: "failed", state: .attention,
            source: "Reported by the server", controls: [offer]
        )]
        guard case .success(let plan) = CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: false) else {
            return XCTFail("Expected a plan")
        }
        var spent: Set<String> = []
        let approval = Approval(
            offerID: plan.offerID, planHash: plan.planHash, host: plan.host, nonce: "n1", deviceID: "device"
        )
        let (after, outcome) = CompanionEngine.apply(
            approval: approval, plan: plan, snapshot: snapshot, spent: &spent
        )
        guard case .applied(let summary, _) = outcome else { return XCTFail("Expected the fixture to apply") }
        XCTAssertEqual(after.units.first?.state, .unavailable)
        XCTAssertEqual(Array(after.history.dropFirst()), snapshot.history)
        XCTAssertEqual(after.history.count, snapshot.history.count + 1)
        XCTAssertEqual(after.history.first?.title, plan.title)
        XCTAssertEqual(after.history.first?.id, "audit-n1")
        XCTAssertEqual(after.history.first?.detail, summary)
        XCTAssertEqual(after.history.first?.state, .healthy)

        let replay = CompanionEngine.apply(approval: approval, plan: plan, snapshot: after, spent: &spent)
        assertAuditedRefusal(replay, before: after, plan: plan, reason: "This approval was already used.")
        let replayAgain = CompanionEngine.apply(approval: approval, plan: plan, snapshot: replay.0, spent: &spent)
        assertAuditedRefusal(replayAgain, before: replay.0, plan: plan, reason: "This approval was already used.")
        let history = replayAgain.0.history
        let mirroredReceiptIDs: Set<String> = ["audit-\(approval.nonce)"]
        let displayedAudits = history.filter { !mirroredReceiptIDs.contains($0.id) }
        XCTAssertEqual(history.filter { mirroredReceiptIDs.contains($0.id) }.count, 1)
        XCTAssertEqual(displayedAudits.map(\.state), [.attention, .attention])
        XCTAssertEqual(Set(displayedAudits.map(\.id)).count, 2)

        let mismatch = Approval(
            offerID: plan.offerID, planHash: "other", host: plan.host, nonce: "n2", deviceID: "device"
        )
        let wrong = CompanionEngine.apply(approval: mismatch, plan: plan, snapshot: after, spent: &spent)
        assertAuditedRefusal(wrong, before: after, plan: plan, reason: "The approval does not match this plan.")

        let incomplete = Approval(
            offerID: plan.offerID, planHash: plan.planHash, host: plan.host, nonce: "", deviceID: "device"
        )
        let missing = CompanionEngine.apply(approval: incomplete, plan: plan, snapshot: after, spent: &spent)
        assertAuditedRefusal(missing, before: after, plan: plan, reason: "The approval is incomplete.")
        XCTAssertEqual(spent, [approval.nonce])
    }

    func testFixtureAndReplanRefusalsEachAddOneAuditRow() throws {
        let offer = ControlPolicy.offer(
            id: "unit/unit-app/start", title: "Start Sample App Unit", place: "On The Server", risk: "Fixture"
        )
        var fixture = pairedEmpty()
        fixture.units = [ReadingRow(
            id: "unit-app", title: "Sample App Unit", detail: "failed", state: .attention,
            source: "Reported by the server", controls: [offer]
        )]
        let plan = try CompanionEngine.plan(offer: offer, snapshot: fixture, inFlight: false).get()
        let approval = Approval(
            offerID: plan.offerID, planHash: plan.planHash, host: plan.host, nonce: "n", deviceID: "device"
        )
        var spent: Set<String> = []
        var reported = fixture
        reported.connection = .reported
        for unavailable in [CompanionSnapshot.disconnected, reported] {
            let result = CompanionEngine.apply(approval: approval, plan: plan, snapshot: unavailable, spent: &spent)
            assertAuditedRefusal(result, before: unavailable, plan: plan, reason: CompanionEngine.noBridge)
        }

        var changed = fixture
        changed.units[0].detail = "State changed after review"
        var missing = fixture
        missing.units = []
        for stalePlan in [changed, missing] {
            let result = CompanionEngine.apply(approval: approval, plan: plan, snapshot: stalePlan, spent: &spent)
            assertAuditedRefusal(result, before: stalePlan, plan: plan, reason: "The target or plan changed.")
        }
        XCTAssertTrue(spent.isEmpty)
    }

    func testNotRemoteOfferCannotApplyEvenIfACallerBuildsAPlan() {
        let offer = ControlPolicy.offer(
            id: "bearer/bearer-1/rotate", title: "Rotate", place: "On The Mac", risk: "No"
        )
        let snapshot = pairedEmpty()
        let refused = CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: false)
        guard case .failure = refused else { return XCTFail("A Mac-only offer must not plan") }

        let forged = ActionPlan(
            offerID: offer.id, title: offer.title, place: offer.place, host: "mac",
            steps: [], planHash: "x", risk: offer.risk, needsSecondTap: false
        )
        let approval = Approval(offerID: forged.offerID, planHash: forged.planHash, host: "mac", nonce: "n", deviceID: "d")
        var spent: Set<String> = []
        let outcome = CompanionEngine.apply(approval: approval, plan: forged, snapshot: snapshot, spent: &spent)
        assertAuditedRefusal(outcome, before: snapshot, plan: forged, reason: ControlPolicy.bearerReason)
        XCTAssertTrue(spent.isEmpty)
    }

    #if DEBUG
    func testFixtureCoversEveryPanelAndRejectsAWrongPairingCode() {
        let fixture = CompanionSnapshot.fixture
        XCTAssertEqual(fixture.connection, .fixture)
        for destination in PhoneDestination.allCases where destination != .overview && destination != .actionHistory {
            XCTAssertFalse(fixture.rows(for: destination).isEmpty, destination.rawValue)
        }
        XCTAssertFalse(fixture.history.isEmpty)
        XCTAssertTrue(CompanionSnapshot.acceptPairingCode(
            CompanionSnapshot.pairingCode(fingerprint: CompanionSnapshot.fixtureHostFingerprint)
        ))
        XCTAssertFalse(CompanionSnapshot.acceptPairingCode("muster-fixture/1/nope"))
        XCTAssertFalse(CompanionSnapshot.acceptPairingCode("https://example.invalid/pair"))
    }
    #endif

    func testWorstStateStaysPreciseAndAttentionQueueIsStable() {
        var snapshot = pairedEmpty()
        snapshot.services = [
            ReadingRow(id: "svc-ok", title: "Fine", detail: "running", state: .healthy, source: "Mac"),
            ReadingRow(id: "svc-off", title: "Quiet", detail: "not reported", state: .unavailable, source: "Mac"),
        ]
        snapshot.units = [
            ReadingRow(id: "unit-bad", title: "Broken", detail: "failed", state: .attention, source: "Server"),
            ReadingRow(id: "unit-off", title: "Muted", detail: "not reported", state: .unavailable, source: "Server"),
        ]
        snapshot.seats = [
            ReadingRow(id: "seat-bad", title: "Stale", detail: "needs a look", state: .attention, source: "Fleet"),
        ]

        XCTAssertEqual(snapshot.worstState(for: .services), .unavailable)
        XCTAssertEqual(snapshot.worstState(for: .serverStatus), .attention)
        XCTAssertNil(snapshot.worstState(for: .overview))

        // Attention before unavailable; within one severity the sidebar's
        // panel order decides, so Units (serverStatus) precedes Seats.
        XCTAssertEqual(snapshot.attentionItems.map(\.id), [
            "serverStatus/unit-bad", "seats/seat-bad", "services/svc-off", "serverStatus/unit-off",
        ])
        XCTAssertEqual(snapshot.attentionItems.first?.destination, .serverStatus)
    }

    func testDisconnectedHasNoAttentionQueueOrWorstState() {
        let snapshot = CompanionSnapshot.disconnected
        XCTAssertTrue(snapshot.attentionItems.isEmpty)
        XCTAssertNil(snapshot.worstState(for: .services))
    }

    private func assertAuditedRefusal(
        _ result: (CompanionSnapshot, ApplyOutcome), before: CompanionSnapshot, plan: ActionPlan,
        reason: String, file: StaticString = #filePath, line: UInt = #line
    ) {
        var snapshot = result.0
        guard case .refused(let text) = result.1 else {
            return XCTFail("Expected a refusal", file: file, line: line)
        }
        XCTAssertTrue(text.hasPrefix(reason), file: file, line: line)
        XCTAssertEqual(snapshot.history.count, before.history.count + 1, file: file, line: line)
        guard let refusal = snapshot.history.first else { return }
        XCTAssertEqual(refusal.title, plan.title, file: file, line: line)
        XCTAssertEqual(refusal.detail, text, file: file, line: line)
        XCTAssertEqual(refusal.state, .attention, file: file, line: line)
        XCTAssertTrue(refusal.id.hasPrefix("fixture-attempt-"), file: file, line: line)
        XCTAssertFalse(before.history.contains { $0.id == refusal.id }, file: file, line: line)
        snapshot.history.removeFirst()
        XCTAssertEqual(snapshot, before, file: file, line: line)
    }

    private func pairedEmpty() -> CompanionSnapshot {
        var snapshot = CompanionSnapshot.disconnected
        snapshot.connection = .fixture
        snapshot.banner = "Fixture"
        return snapshot
    }
}
