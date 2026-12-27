import MusterKit
import XCTest

/// The verdict word follows the place cards it is computed from, in the projection and in
/// every later reconciliation.
final class SnapshotVerdictTests: XCTestCase {
    private func row(_ id: String, _ state: ReadingState) -> ReadingRow {
        ReadingRow(id: id, title: id, detail: "", state: state, source: "test")
    }

    func testVerdictForTwoCards() {
        let ok = PlaceCard(state: .healthy, line: "OK", source: "test")
        let attention = PlaceCard(state: .attention, line: "Needs a look", source: "test")
        let unavailable = PlaceCard(state: .unavailable, line: "No report", source: "test")
        XCTAssertEqual(CompanionSnapshot.verdict(mac: ok, server: ok), "Both Places Current")
        XCTAssertEqual(CompanionSnapshot.verdict(mac: attention, server: ok), "Needs Attention")
        XCTAssertEqual(CompanionSnapshot.verdict(mac: ok, server: attention), "Needs Attention")
        XCTAssertEqual(CompanionSnapshot.verdict(mac: unavailable, server: ok), "Incomplete Reports")
        XCTAssertEqual(CompanionSnapshot.verdict(mac: unavailable, server: attention), "Needs Attention")
    }

    func testReconcilingHealthyRowsClearsTheVerdict() {
        var snapshot = CompanionSnapshot.disconnected
        snapshot.connection = .fixture
        snapshot.verdict = "Needs Attention"
        snapshot.services = [row("svc", .healthy)]
        snapshot.units = [row("unit", .healthy)]
        snapshot.reconcileCards()
        XCTAssertEqual(snapshot.mac.state, .healthy)
        XCTAssertEqual(snapshot.server.state, .healthy)
        XCTAssertEqual(snapshot.verdict, "Both Places Current")
    }

    func testReconcilingKeepsAttentionWhileARowNeedsIt() {
        var snapshot = CompanionSnapshot.disconnected
        snapshot.connection = .fixture
        snapshot.verdict = "Both Places Current"
        snapshot.services = [row("svc", .healthy)]
        snapshot.agents = [row("agent", .attention)]
        snapshot.units = [row("unit", .healthy)]
        snapshot.reconcileCards()
        XCTAssertEqual(snapshot.mac.state, .attention)
        XCTAssertEqual(snapshot.verdict, "Needs Attention")
    }

    func testReconcilingNeverInventsAVerdictFromMissingReports() {
        var snapshot = CompanionSnapshot.disconnected
        snapshot.connection = .reported
        snapshot.verdict = CompanionSnapshot.noFleetVerdict
        snapshot.services = [row("svc", .healthy)]
        snapshot.units = [row("unit", .healthy)]
        snapshot.reconcileCards()
        XCTAssertEqual(snapshot.verdict, CompanionSnapshot.noFleetVerdict)
    }

    func testReconcilingWithoutRowsLeavesTheCardsAndTheVerdictAlone() {
        var snapshot = CompanionSnapshot.disconnected
        snapshot.connection = .fixture
        snapshot.mac = PlaceCard(state: .unavailable, line: "No Mac Report", source: "No reading")
        snapshot.server = PlaceCard(state: .unavailable, line: "No Server Report", source: "No reading")
        snapshot.verdict = "Incomplete Reports"
        snapshot.reconcileCards()
        XCTAssertEqual(snapshot.mac.state, .unavailable)
        XCTAssertEqual(snapshot.server.state, .unavailable)
        XCTAssertEqual(snapshot.verdict, "Incomplete Reports")
    }
}
