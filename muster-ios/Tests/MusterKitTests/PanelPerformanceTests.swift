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

    /// A report with the same large panel in every destination that carries rows.
    private func makeSnapshot(_ rowsPerPanel: Int) -> CompanionSnapshot {
        var snapshot = CompanionSnapshot.disconnected
        snapshot.connection = .reported
        let rows = makeRows(rowsPerPanel)
        snapshot.services = rows
        snapshot.agents = rows
        snapshot.grid = rows
        snapshot.drift = rows
        snapshot.seatSetup = rows
        snapshot.units = rows
        snapshot.operatorRows = rows
        snapshot.resources = rows
        snapshot.updates = rows
        snapshot.apps = rows
        snapshot.seats = rows
        snapshot.knobs = rows
        snapshot.tools = rows
        snapshot.processes = rows
        snapshot.machines = rows
        snapshot.bearers = rows
        snapshot.about = rows
        return snapshot
    }

    /// The search the phone answered before the index existed, kept here so the index
    /// can be held against it query by query.
    private func rowByRowSearch(_ snapshot: CompanionSnapshot, _ query: String) -> [QuickMatch] {
        let terms = query.lowercased().split(whereSeparator: \.isWhitespace).map(String.init)
        var exact = [QuickMatch](), objects = [QuickMatch](), panels = [QuickMatch]()
        for panel in PhoneDestination.allCases {
            let name = panel.title.lowercased()
            let group = panel.tab.title.lowercased()
            let keywords = [name, group, panel.searchTerms].joined(separator: " ")
            if terms.allSatisfy({ keywords.contains($0) }) {
                let match = QuickMatch(panel: panel, rowID: nil)
                if name == terms.joined(separator: " ") { exact.append(match) }
                else { panels.append(match) }
            }
            guard !terms.isEmpty else { continue }
            for row in snapshot.rows(for: panel) {
                let explicit = ([row.title, row.source, row.detail, name] + row.controls.map(\.title)
                    + row.evidence.map(\.value)).joined(separator: " ").lowercased()
                guard terms.allSatisfy({ explicit.contains($0) }) else { continue }
                let match = QuickMatch(panel: panel, rowID: row.id)
                if row.title.lowercased() == terms.joined(separator: " ") { exact.append(match) }
                else { objects.append(match) }
            }
        }
        return exact + objects + panels
    }

    func testSearchIndexAnswersWhatTheRowByRowSearchAnswers() throws {
        let snapshot = makeSnapshot(25)
        let index = SnapshotSearchIndex(snapshot)
        let queries = ["", " ", "service", "restart", "service 19", "pm2", "row-3", "keep-running",
                       "reported by the mac", "server status", "nothing here matches", "SERVICE 19"]
        for query in queries {
            let expected = rowByRowSearch(snapshot, query)
            XCTAssertEqual(index.search(query), expected, query)
            XCTAssertEqual(snapshot.search(query), expected, query)
        }
        // A panel name still matches its own rows, and a lookup answers the same row.
        let first = try XCTUnwrap(index.search("service 19").first)
        let key = ReadingKey(first.panel, first.rowID ?? "")
        XCTAssertEqual(index.row(for: key), snapshot.reading(key))
        XCTAssertNil(index.row(for: ReadingKey(.services, "no-such-row")))
    }

    /// The build happens once per snapshot, so the burst of keystrokes that follows it
    /// only scans text that is already prepared.
    func testSearchIndexBuildsOnceAndAnswersAKeystrokeBurstQuickly() {
        let snapshot = makeSnapshot(200)
        let started = Date()
        let index = SnapshotSearchIndex(snapshot)
        var matches = [QuickMatch]()
        for query in ["s", "se", "ser", "serv", "servi", "servic", "service"] {
            matches = index.search(query)
        }
        let elapsed = Date().timeIntervalSince(started)
        print("SnapshotSearchIndex 3,400 rows: build and seven keystrokes in \(elapsed) s")
        XCTAssertFalse(matches.isEmpty)
        XCTAssertLessThan(elapsed, 5.0, "Indexing a large report and answering a burst of keystrokes must stay interactive")
    }
}
