import Foundation
import MusterKit
import XCTest

final class PanelSearchTests: XCTestCase {
    func testEmptyQueryListsEveryPanelInSidebarOrder() {
        let panels = PanelSearch.panels(matching: "")
        XCTAssertEqual(panels.map(\.rawValue), PhoneDestination.listed(in: .mac).map(\.rawValue)
            + PhoneDestination.listed(in: .server).map(\.rawValue)
            + PhoneDestination.listed(in: .fleet).map(\.rawValue))
        XCTAssertFalse(panels.contains(.overview))
        XCTAssertFalse(panels.contains(.actionHistory))
    }

    func testWholeTitleComesFirst() {
        XCTAssertEqual(PanelSearch.panels(matching: "seats").first, .seats)
        XCTAssertEqual(PanelSearch.panels(matching: "operator").first, .operator)
    }

    func testTitlePrefixBeatsTitlePartBeatsKeyword() {
        XCTAssertEqual(PanelSearch.panels(matching: "server").first, .serverStatus)
        // "Apps & Work" holds the whole phrase, so it outranks a keyword-only match.
        XCTAssertEqual(PanelSearch.panels(matching: "apps").first, .appsAndWork)
        // No title holds "knobs", so the keyword match leads.
        XCTAssertEqual(PanelSearch.panels(matching: "knobs").first, .controls)
    }

    func testKeywordsFromThePhonesOwnModel() {
        // The Mac's Quick Open has words the phone's model does not carry; the phone
        // answers with the keywords its own model holds.
        XCTAssertEqual(PanelSearch.panels(matching: "hetzner"), PhoneDestination.listed(in: .server))
        XCTAssertEqual(PanelSearch.panels(matching: "pm2"), [.services])
        XCTAssertEqual(PanelSearch.panels(matching: "hog hunter"), [.macAgents])
        XCTAssertEqual(PanelSearch.panels(matching: "infisical"), [.controls])
        XCTAssertEqual(PanelSearch.panels(matching: "systemd"), [.serverStatus])
    }

    func testEveryWordMustMatch() {
        XCTAssertEqual(PanelSearch.panels(matching: "wake letters"), [.operator])
        XCTAssertTrue(PanelSearch.panels(matching: "wake knobs").isEmpty)
    }

    func testScopeWordsNameThePlaceRatherThanAKeyword() {
        let server = PanelSearch.panels(matching: "server")
        XCTAssertEqual(Set(server), Set(PhoneDestination.listed(in: .server)))
        // A title that starts with the word outranks a panel that only sits on the server.
        XCTAssertEqual(server.first, .serverStatus)
        XCTAssertFalse(server.contains(.services))
        XCTAssertEqual(Set(PanelSearch.panels(matching: "mac")), Set(PhoneDestination.listed(in: .mac)))
        XCTAssertEqual(Set(PanelSearch.panels(matching: "fleet")), Set(PhoneDestination.listed(in: .fleet)))
        // The Mac's own scope word reaches the Mac's panels, not the server's.
        XCTAssertEqual(PanelSearch.panels(matching: "mac pm2"), [.services])
    }

    func testSearchIsCaseAndDiacriticInsensitive() {
        XCTAssertEqual(PanelSearch.panels(matching: "SEATS").first, .seats)
        XCTAssertEqual(PanelSearch.panels(matching: "Apps & Work").first, .appsAndWork)
    }

    func testTabsCanBeNarrowed() {
        XCTAssertEqual(PanelSearch.panels(matching: "", in: [.server]), PhoneDestination.listed(in: .server))
        XCTAssertEqual(PanelSearch.panels(matching: "seats", in: [.server]), [])
    }

    func testEveryPanelIsReachableByItsOwnTitle() {
        for panel in PhoneDestination.allCases where panel != .overview && panel != .actionHistory {
            XCTAssertTrue(
                PanelSearch.panels(matching: panel.title).contains(panel),
                "\(panel.title) must be reachable from the panel search"
            )
        }
    }
}
