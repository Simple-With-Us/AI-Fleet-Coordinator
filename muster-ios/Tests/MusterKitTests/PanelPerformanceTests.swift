import Foundation
import MusterKit
import XCTest

final class PanelPerformanceTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_797_716_520)

    private func makeRows(_ count: Int) -> [ReadingRow] {
        (0..<count).map { index in
            var row = ReadingRow(
                id: "row-\(index)", title: "Service \(index)", detail: "Running, keep-running",
                state: index % 3 == 0 ? .attention : (index % 5 == 0 ? .unavailable : .healthy),
                source: "Reported by the Mac",
                controls: [ControlPolicy.offer(
                    id: "service/row-\(index)/restart", title: "Restart Service \(index)",
                    place: "On The Mac", risk: "Restarts the sample only."
                )]
            )
            row.observation = ObservationStamp(
                collectedAt: now.addingTimeInterval(-Double(index % 40) * 60),
                validFor: 45 * 60, generation: "g-\(index)"
            )
            row.evidence = [EvidenceField("Manager", "pm2"), EvidenceField("Policy", "Keep running")]
            return row
        }
    }

    /// A generous bound. The measured time is written into the commit body; this only
    /// fails when a change turns one pass over a large panel into a quadratic one.
    func testIndexingAndSortingTwoThousandRowsIsFast() {
        let rows = makeRows(2_000)
        let started = Date()
        let index = PanelIndex(rows: rows)
        let sorted = index.sortedBySeverity(at: now)
        let filtered = index.matching("service 19")
        let elapsed = Date().timeIntervalSince(started)
        print("PanelIndex 2,000 rows: map, sort and filter in \(elapsed) s")
        XCTAssertEqual(sorted.count, 2_000)
        XCTAssertEqual(sorted.first?.state, .attention)
        XCTAssertFalse(filtered.isEmpty)
        XCTAssertLessThan(elapsed, 5.0, "Indexing and sorting 2,000 rows must stay interactive")
    }

    func testLookupDoesNotScanThePanel() {
        let index = PanelIndex(rows: makeRows(2_000))
        let started = Date()
        for offset in 0..<2_000 {
            XCTAssertNotNil(index.row(id: "row-\(offset)"))
        }
        let elapsed = Date().timeIntervalSince(started)
        print("PanelIndex 2,000 lookups: \(elapsed) s")
        XCTAssertLessThan(elapsed, 5.0)
    }

    func testPresentationOverALargePanelKeepsEveryRow() {
        let rows = makeRows(2_000)
        let presentation = PanelPresentation(rows: rows, now: now)
        XCTAssertEqual(presentation.rows.count, 2_000)
        // Every row is inside its own 45-minute window here.
        XCTAssertEqual(presentation.state, .content)
    }
}
