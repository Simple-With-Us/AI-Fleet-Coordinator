import Foundation
import MusterKit
import XCTest

final class PanelPresentationTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_797_716_520)
    private let collected = Date(timeIntervalSince1970: 1_797_716_520 - 180)

    private func row(
        _ id: String, state: ReadingState = .healthy, collectedAt: Date? = nil,
        validFor: TimeInterval = 45 * 60
    ) -> ReadingRow {
        var item = ReadingRow(id: id, title: id.capitalized, detail: "Reported", state: state, source: "Reported by the server")
        if let collectedAt {
            item.observation = ObservationStamp(collectedAt: collectedAt, validFor: validFor, generation: "g-" + id)
        }
        return item
    }

    func testCurrentRowsAreContentWithNoBanner() {
        let presentation = PanelPresentation(rows: [row("a", collectedAt: collected)], now: now)
        XCTAssertEqual(presentation.state, .content)
        XCTAssertNil(presentation.banner)
        XCTAssertEqual(presentation.rows.map(\.id), ["a"])
    }

    func testNoRowsIsEmpty() {
        let presentation = PanelPresentation(rows: [], now: now)
        XCTAssertEqual(presentation.state, .empty)
        XCTAssertEqual(presentation.banner, "No readings have been reported.")
    }

    func testLoadingOnlyWhenNothingHasArrivedYet() {
        let loading = PanelPresentation(rows: [], isLoading: true, now: now)
        XCTAssertEqual(loading.state, .loading)
        XCTAssertEqual(loading.banner, "Checking for a new report.")
        // A refresh over rows the phone already holds never hides them.
        let refreshing = PanelPresentation(rows: [row("a", collectedAt: collected)], isLoading: true, now: now)
        XCTAssertEqual(refreshing.state, .content)
    }

    func testReportPastItsOwnWindowIsStale() {
        let old = row("a", collectedAt: collected.addingTimeInterval(-45 * 60), validFor: 45 * 60)
        let presentation = PanelPresentation(rows: [old], now: now)
        XCTAssertEqual(presentation.state, .stale)
        XCTAssertEqual(presentation.banner, "Updated 2:54 PM.\u{00A0} This report is past its freshness window.")
    }

    func testSavedReportIsStaleUntilAFreshOneArrives() {
        let presentation = PanelPresentation(rows: [row("a", collectedAt: collected)], restoredFromCache: true, now: now)
        XCTAssertEqual(presentation.state, .stale)
        XCTAssertEqual(presentation.banner, "Saved report from 3:39 PM.\u{00A0} Waiting for a new report.")
    }

    func testTheOldestSourceDecidesAPanelThatMixesWindows() {
        let fresh = row("fresh", collectedAt: collected, validFor: 45 * 60)
        let old = row("old", collectedAt: collected.addingTimeInterval(-20 * 60), validFor: 15 * 60)
        let presentation = PanelPresentation(rows: [fresh, old], now: now)
        XCTAssertEqual(presentation.state, .stale)
        XCTAssertEqual(presentation.freshness, ReadingFreshness(collectedAt: old.observation!.collectedAt, validFor: 15 * 60))
    }

    func testFailedFetchKeepsTheCachedReportVisible() {
        let presentation = PanelPresentation(rows: [row("a", collectedAt: collected)], lastFetchFailed: true, now: now)
        XCTAssertEqual(presentation.state, .error)
        XCTAssertEqual(presentation.rows.map(\.id), ["a"])
        XCTAssertEqual(presentation.banner, "The last check failed.\u{00A0} Showing the report from 3:39 PM.")
    }

    func testFailedFetchWithNothingSaved() {
        let presentation = PanelPresentation(rows: [], lastFetchFailed: true, now: now)
        XCTAssertEqual(presentation.state, .error)
        XCTAssertEqual(presentation.banner, "The last check failed.\u{00A0} No report is saved.")
    }

    func testFailedFetchOutranksStaleAndEmpty() {
        let old = row("a", collectedAt: collected.addingTimeInterval(-90 * 60))
        XCTAssertEqual(PanelPresentation(rows: [old], lastFetchFailed: true, now: now).state, .error)
        XCTAssertEqual(PanelPresentation(rows: [], isLoading: true, lastFetchFailed: true, now: now).state, .loading)
    }

    func testRowsWithoutAnObservationAreNotCalledStale() {
        let presentation = PanelPresentation(rows: [row("a")], now: now)
        XCTAssertEqual(presentation.state, .content)
        XCTAssertNil(presentation.freshness)
    }
}

final class PanelIndexTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_797_716_520)

    private func row(_ id: String, _ title: String, state: ReadingState = .healthy) -> ReadingRow {
        var item = ReadingRow(id: id, title: title, detail: "Detail " + id, state: state, source: "Reported by the Mac")
        item.observation = ObservationStamp(collectedAt: now.addingTimeInterval(-60), validFor: 45 * 60, generation: id)
        return item
    }

    func testRowLookupIsByIdAndKeepsTheFirstOfADuplicate() {
        let index = PanelIndex(rows: [row("a", "Alpha"), row("b", "Beta"), row("a", "Alpha Again")])
        XCTAssertEqual(index.row(id: "a")?.title, "Alpha")
        XCTAssertEqual(index.row(id: "b")?.title, "Beta")
        XCTAssertNil(index.row(id: "missing"))
        XCTAssertEqual(index.count, 3)
    }

    func testMatchingKeepsThePanelOrderAndNeedsEveryWord() {
        let index = PanelIndex(rows: [
            row("a", "Server Status Timer"), row("b", "Sample App Unit"), row("c", "Host Metrics"),
        ])
        XCTAssertEqual(index.matching("").map(\.id), ["a", "b", "c"])
        XCTAssertEqual(index.matching("   ").map(\.id), ["a", "b", "c"])
        XCTAssertEqual(index.matching("unit").map(\.id), ["b"])
        XCTAssertEqual(index.matching("unit sample").map(\.id), ["b"])
        XCTAssertEqual(index.matching("unit metrics").map(\.id), [])
    }

    func testMatchingReadsEvidenceAndControlTitles() {
        var item = row("a", "Alpha")
        item.evidence = [EvidenceField("Unit", "sample-reporting.timer")]
        item.controls = [ControlPolicy.offer(id: "unit/a/restart", title: "Restart Reporting Timer", place: "On The Server", risk: "x")]
        let index = PanelIndex(rows: [item])
        XCTAssertEqual(index.matching("reporting").map(\.id), ["a"])
        XCTAssertEqual(index.matching("restart").map(\.id), ["a"])
        XCTAssertEqual(index.matching("hetzner").map(\.id), [])
    }

    func testSeveritySortLeadsWithTheWorstReadingAndIsStable() {
        let index = PanelIndex(rows: [
            row("ok-1", "OK One"), row("bad-1", "Bad One", state: .attention),
            row("off-1", "Off One", state: .unavailable), row("ok-2", "OK Two"),
            row("bad-2", "Bad Two", state: .attention),
        ])
        XCTAssertEqual(index.sortedBySeverity(at: now).map(\.id), ["bad-1", "bad-2", "off-1", "ok-1", "ok-2"])
    }

    func testSeveritySortReadsTheDisplayedState() {
        var stale = row("stale", "Stale")
        stale.observation = ObservationStamp(collectedAt: now.addingTimeInterval(-90 * 60), validFor: 45 * 60, generation: "g")
        let index = PanelIndex(rows: [row("ok", "OK"), stale])
        // A reading past its window reads as unavailable, never as OK.
        XCTAssertEqual(index.sortedBySeverity(at: now).map(\.id), ["stale", "ok"])
    }

    func testOldestStampIsThePanelsFreshness() {
        let index = PanelIndex(rows: [
            row("a", "Alpha"), row("b", "Beta"),
        ])
        XCTAssertEqual(index.oldestStamp?.collectedAt, now.addingTimeInterval(-60))
        XCTAssertNil(PanelIndex(rows: []).oldestStamp)
    }
}
