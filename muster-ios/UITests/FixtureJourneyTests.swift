import CoreGraphics
import UIKit
import XCTest

final class FixtureJourneyTests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    @MainActor
    func testReporterIssueOpensReviewWithTheReportedUnitAndScope() {
        let app = launchFixture()
        for (panel, title) in [("services", "Mac"), ("serverStatus", "Server")] {
            let host = element("overview.host." + panel, in: app)
            XCTAssertTrue(host.waitForExistence(timeout: 30))
            XCTAssertTrue(host.label.contains(title), host.label)
        }
        let timer = element("reading.serverStatus.unit-status", in: app)
        seek(timer, in: element("overview.list", in: app))
        XCTAssertLessThan(timer.frame.height, app.frame.height * 0.4,
                          "The default alert row should keep the diagnosis in view.")
        timer.tap()

        let recovery = element("report.recovery", in: app)
        XCTAssertTrue(recovery.waitForExistence(timeout: 12))
        capture("Timer Diagnosis")
        XCTAssertTrue(recovery.label.contains("reporting timer is stopped"), "Observed label \(recovery.label)")

        let restart = element("offer.unit.unit-status.restart", in: app)
        seek(restart, in: element("reading.list", in: app))
        restart.tap()

        XCTAssertTrue(app.navigationBars["Plan Review"].waitForExistence(timeout: 12))
        let target = element("plan.target.value", in: app)
        let scope = element("plan.scope.value", in: app)
        XCTAssertTrue(target.waitForExistence(timeout: 12))
        XCTAssertTrue(scope.exists)
        XCTAssertEqual(target.value as? String, "sample-reporting.timer")
        XCTAssertEqual(scope.value as? String, "User")
        XCTAssertFalse(app.textFields.matching(identifier: "plan.scope.value").firstMatch.exists)
        XCTAssertFalse(app.alerts.firstMatch.exists)
        capture("Timer Review")
    }

    @MainActor
    func testLargestTextKeepsHostNamesCountsAndAgesTogether() {
        let app = launchFixture(largestText: true)
        let list = element("overview.list", in: app)
        for (panel, title) in [("services", "Mac"), ("serverStatus", "Server")] {
            let host = element("overview.host." + panel, in: app)
            seek(host, in: list)
            XCTAssertTrue(host.label.contains(title), host.label)
            XCTAssertTrue(host.label.contains("flagged"), host.label)
            XCTAssertTrue(host.label.contains("Oldest"), host.label)
            XCTAssertGreaterThan(host.frame.height, 120, "Confirm accessibility-size layout is active.")
            XCTAssertGreaterThan(host.frame.width, min(420, app.frame.width * 0.6),
                                 "Use a full-width list instead of a narrow iPad column at maximum text size.")
            capture("Largest Text " + title)
        }
    }

    @MainActor
    func testFixturePinsAreIsolatedAcrossLaunches() {
        let app = launchFixture()
        let services = element("overview.host.services", in: app)
        XCTAssertTrue(services.waitForExistence(timeout: 30))
        services.tap()
        let pin = app.buttons["Pin to Overview"]
        XCTAssertTrue(pin.waitForExistence(timeout: 12))
        XCTAssertTrue(pin.wait(for: \.isHittable, toEqual: true, timeout: 12))
        pin.tap()
        let unpin = app.buttons["Unpin From Overview"]
        XCTAssertTrue(unpin.waitForExistence(timeout: 12))

        app.terminate()
        app.launch()
        XCTAssertTrue(services.waitForExistence(timeout: 30))
        services.tap()
        XCTAssertTrue(pin.waitForExistence(timeout: 12))
        XCTAssertFalse(unpin.exists)
    }

    @MainActor
    func testSeatComparisonShowsDifferencesAndRetainsSelectionAndFilter() {
        let app = launchFixture()
        selectSpace("Fleet", in: app)
        let seats = element("panel.seats", in: app)
        seek(seats, in: element("fleet.list", in: app))
        seats.tap()

        let compare = element("seats.compare", in: app)
        XCTAssertTrue(compare.waitForExistence(timeout: 12))
        compare.tap()

        let list = element("comparison.list", in: app)
        let comparison = element("comparison.toggle", in: app)
        let firstRule = element("comparison.rule.sample-instructions", in: app)
        let sharedRule = element("comparison.rule.sample-shared-instructions", in: app)
        XCTAssertTrue(comparison.waitForExistence(timeout: 12))
        waitForValue("Showing Differences · 6 of 7 Checks", on: comparison)
        seek(firstRule, in: list)
        capture("Seat Differences")
        // The count covers the whole data set, including rows SwiftUI has not
        // materialized. The second instructions check is the single matching pair.
        XCTAssertFalse(sharedRule.exists)

        seek(comparison, in: list, direction: .earlier)
        comparison.tap()
        waitForValue("Showing All Checks · 7 of 7 Checks", on: comparison)
        seek(sharedRule, in: list)
        XCTAssertTrue(sharedRule.label.localizedCaseInsensitiveContains("Shared Instructions"))
        capture("All Checks")

        let seatFilter = app.buttons.matching(identifier: "comparison.seats").firstMatch
        seek(seatFilter, in: list, direction: .earlier)
        waitForValue("2 Selected", on: seatFilter)
        toggleServerSeat(in: app, selecting: false)
        waitForValue("1 Selected", on: seatFilter)
        XCTAssertTrue(app.staticTexts["Select Two Or More Seats"].waitForExistence(timeout: 12))

        selectSpace("Overview", in: app)
        XCTAssertTrue(element("overview.list", in: app).waitForExistence(timeout: 12))
        selectSpace("Fleet", in: app)
        XCTAssertTrue(comparison.waitForExistence(timeout: 12))
        waitForValue("Showing All Checks", on: comparison)
        waitForValue("1 Selected", on: seatFilter)
        XCTAssertTrue(app.staticTexts["Select Two Or More Seats"].exists)

        toggleServerSeat(in: app, selecting: true)
        waitForValue("2 Selected", on: seatFilter)
        waitForValue("Showing All Checks · 7 of 7 Checks", on: comparison)
        seek(sharedRule, in: list)
    }

    @MainActor
    func testSearchOpensTheNamedPanel() {
        let app = launchFixture()
        selectSpace("Search", in: app)
        let field = searchField(in: app)
        XCTAssertTrue(field.waitForExistence(timeout: 30), "The Search screen must show its search field.")
        field.tap()
        field.typeText("Virtual Machines")

        // A whole panel name ranks first, so the first result is the panel itself.
        let panel = labeledExactly("Virtual Machines", in: app)
        XCTAssertTrue(panel.waitForExistence(timeout: 12), "Typing a panel name must list that panel.")
        XCTAssertTrue(panel.wait(for: \.isHittable, toEqual: true, timeout: 12), panel.debugDescription)
        panel.tap()

        XCTAssertTrue(app.navigationBars["Virtual Machines"].waitForExistence(timeout: 12),
                      "The panel named in the search must open.")
        capture("Search Panel")
    }

    @MainActor
    func testSearchVerbOpensReviewAndNeverRunsAnything() {
        let app = launchFixture()
        selectSpace("Search", in: app)
        let field = searchField(in: app)
        XCTAssertTrue(field.waitForExistence(timeout: 30), "The Search screen must show its search field.")
        field.tap()
        field.typeText("restart")

        // A verb finds its subject and never invokes an offer.
        let hit = element("reading.services", in: app)
        XCTAssertTrue(hit.waitForExistence(timeout: 12), "A verb must find the reading it names.")
        XCTAssertTrue(hit.label.contains("Sample Core Service"),
                      "The first match must be the reading the verb names. Observed \(hit.label)")
        XCTAssertFalse(app.navigationBars["Plan Review"].exists, "Searching a verb must not open a review.")
        hit.tap()

        XCTAssertTrue(app.navigationBars["Services"].waitForExistence(timeout: 12),
                      "A verb opens the reading's details screen.")
        XCTAssertTrue(element("reading.list", in: app).waitForExistence(timeout: 12))
        XCTAssertFalse(app.navigationBars["Action Receipt"].exists, "Nothing may run from a search.")

        let restart = element("offer.service.svc-core.restart", in: app)
        seek(restart, in: element("reading.list", in: app))
        restart.tap()
        XCTAssertTrue(app.navigationBars["Plan Review"].waitForExistence(timeout: 12),
                      "The verb's own control opens a review.")
        XCTAssertFalse(app.navigationBars["Action Receipt"].exists, "Reviewing a verb must not run it.")
        capture("Search Verb Review")

        let cancel = app.buttons["Cancel"]
        reveal(cancel, in: app)
        cancel.tap()
        XCTAssertTrue(app.navigationBars["Plan Review"].waitForNonExistence(timeout: 15))
        XCTAssertTrue(app.navigationBars["Services"].waitForExistence(timeout: 12))
        XCTAssertFalse(app.navigationBars["Action Receipt"].exists, "Cancelling a review must leave no receipt.")
    }

    @MainActor
    func testSettingsOffersEveryThemeChoiceAndAboutNamesThisBuild() {
        let app = launchFixture()
        // The tab bar carries a "Settings" button too, so the row is looked up inside the
        // Overview list: this journey is about the Overview's own link.
        let overview = element("overview.list", in: app)
        let settings = overview.descendants(matching: .any)
            .matching(NSPredicate(format: "label == %@", "Settings")).firstMatch
        seek(settings, in: overview)
        settings.tap()
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 12))

        for choice in ["Light", "System", "Dark"] {
            XCTAssertTrue(labeled(choice, in: app).waitForExistence(timeout: 12),
                          "The Theme section must offer \(choice).")
        }
        capture("Settings Themes")

        let about = labeled("About Muster", in: app)
        XCTAssertTrue(about.waitForExistence(timeout: 12), "Settings must reach About Muster.")
        about.tap()
        XCTAssertTrue(app.navigationBars["About Muster"].waitForExistence(timeout: 12))
        XCTAssertTrue(labeled("This Build", in: app).waitForExistence(timeout: 12),
                      "About must name this build.")
        capture("About")
    }

    @MainActor
    func testActivityFilterSwitchesBetweenActionsAndDrift() {
        let app = launchFixture()
        selectSpace("Activity", in: app)

        let drift = element("reading.driftHistory", in: app)
        let audit = labeled("Fixture history", in: app)
        XCTAssertTrue(drift.waitForExistence(timeout: 12), "The All filter shows reported drift.")
        XCTAssertTrue(audit.waitForExistence(timeout: 12), "The All filter shows reported actions.")

        let actions = activityFilter("Actions", in: app)
        XCTAssertTrue(actions.wait(for: \.isHittable, toEqual: true, timeout: 12), actions.debugDescription)
        actions.tap()
        XCTAssertTrue(drift.waitForNonExistence(timeout: 15), "The Actions filter must hide drift.")
        XCTAssertTrue(audit.waitForExistence(timeout: 12), "The Actions filter keeps reported actions.")
        capture("Activity Actions")

        let driftFilter = activityFilter("Drift", in: app)
        XCTAssertTrue(driftFilter.wait(for: \.isHittable, toEqual: true, timeout: 12), driftFilter.debugDescription)
        driftFilter.tap()
        XCTAssertTrue(drift.waitForExistence(timeout: 12), "The Drift filter shows reported drift.")
        XCTAssertTrue(audit.waitForNonExistence(timeout: 15), "The Drift filter must hide reported actions.")
        capture("Activity Drift")
    }

    @MainActor
    func testSimulatedApprovalShowsItsResultAndTheReceiptCanCheckStatus() {
        let app = launchFixture()
        let timer = element("reading.serverStatus.unit-status", in: app)
        seek(timer, in: element("overview.list", in: app))
        timer.tap()

        let restart = element("offer.unit.unit-status.restart", in: app)
        seek(restart, in: element("reading.list", in: app))
        restart.tap()
        XCTAssertTrue(app.navigationBars["Plan Review"].waitForExistence(timeout: 12))

        // The sample control stands in for a biometric approval the simulator cannot give.
        let simulate = app.buttons["Simulate Approval"]
        reveal(simulate, in: app)
        simulate.tap()

        XCTAssertTrue(app.navigationBars["Action Receipt"].waitForExistence(timeout: 15),
                      "An approved sample action opens its receipt.")
        XCTAssertTrue(labeled("Sample Action", in: app).waitForExistence(timeout: 12),
                      "The receipt must say the action was a sample.")
        XCTAssertTrue(labeled("Muster has no confirmed final result", in: app).waitForExistence(timeout: 12),
                      "A sample approval must not claim a final result before the status is checked.")
        capture("Sample Approval Result")

        let check = app.buttons["Check Status"]
        reveal(check, in: app)
        check.tap()

        XCTAssertTrue(check.waitForNonExistence(timeout: 15), "A settled receipt has no status left to check.")
        XCTAssertTrue(app.buttons["Check Unit"].waitForExistence(timeout: 12),
                      "A settled receipt offers its follow-up observation.")
        XCTAssertTrue(labeled("Completed", in: app).waitForExistence(timeout: 12),
                      "Checking the status settles the receipt.")
        capture("Checked Receipt")
    }

    @MainActor
    func testSelectedPanelContentShowsBesideThePanelList() {
        let app = launchFixture()
        selectSpace("Fleet", in: app)
        let list = element("fleet.list", in: app)
        let machines = element("panel.virtualMachines", in: app)
        if UIDevice.current.userInterfaceIdiom == .pad {
            seek(machines, in: list)
        } else {
            // Filter in Fleet so the phone never taps a partially clipped row.
            let field = searchField(in: app)
            XCTAssertTrue(field.wait(for: \.isHittable, toEqual: true, timeout: 12))
            field.tap()
            field.typeText("Virtual Machines")
            XCTAssertTrue(machines.wait(for: \.isHittable, toEqual: true, timeout: 12))
        }
        machines.tap()

        XCTAssertTrue(app.navigationBars["Virtual Machines"].waitForExistence(timeout: 12),
                      "The selected panel opens.")
        let rows = element("reading.virtualMachines", in: app)
        XCTAssertTrue(rows.waitForExistence(timeout: 12), "The selected panel shows its own readings.")
        if UIDevice.current.userInterfaceIdiom == .pad {
            // The panel list keeps its own column, so these readings belong to the detail column.
            XCTAssertTrue(list.waitForExistence(timeout: 12),
                          "The iPad keeps the panel list beside the detail column.")
            XCTAssertFalse(list.frame.contains(rows.frame),
                           "The selected panel's readings must be in the detail column, not the list column.")
        }
        capture("Selected Panel")
    }

    @MainActor
    private func capture(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    @MainActor
    private func launchFixture(largestText: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments += ["--uitest-fixture", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        if largestText {
            app.launchArguments += [
                "-UIPreferredContentSizeCategoryName",
                UIContentSizeCategory.accessibilityExtraExtraExtraLarge.rawValue
            ]
        }
        app.launch()
        let banner = element("connection.sample", in: app)
        XCTAssertTrue(banner.waitForExistence(timeout: 30), "The sample banner must be visible before testing controls.")
        XCTAssertTrue(banner.label.contains("Sample Data"), banner.label)
        capture("Overview")
        return app
    }

    @MainActor
    private func toggleServerSeat(in app: XCUIApplication, selecting: Bool) {
        element("comparison.seats", in: app).tap()
        let option = app.buttons.matching(identifier: "comparison.seat.seat-2").firstMatch
        XCTAssertTrue(option.waitForExistence(timeout: 12))
        XCTAssertTrue(option.wait(for: \.isHittable, toEqual: true, timeout: 12))
        XCTAssertEqual(option.isSelected, !selecting)
        option.tap()
        // The screen re-renders on a timer, and a re-render that lands on the tap can
        // swallow it.  A second tap on the same row is the same toggle, so retry once
        // while the row still reads the state it had before the first tap.
        if !option.wait(for: \.isSelected, toEqual: selecting, timeout: 8), option.isSelected != selecting {
            option.tap()
        }
        XCTAssertTrue(option.wait(for: \.isSelected, toEqual: selecting, timeout: 12), option.debugDescription)
        if !selecting { capture("Filter Seats") }
        let done = element("comparison.done", in: app)
        XCTAssertTrue(done.waitForExistence(timeout: 8))
        done.tap()
        XCTAssertTrue(done.waitForNonExistence(timeout: 15))
    }

    @MainActor
    private func selectSpace(_ name: String, in app: XCUIApplication) {
        let identifier = "space.\(name.lowercased())"
        let tagged = app.buttons.matching(identifier: identifier).firstMatch
        let compact = app.tabBars.buttons.matching(identifier: name).firstMatch
        // The tab bar can still be animating in when a journey starts, so wait for its
        // button to be hittable instead of deciding on one instantaneous look.
        if compact.waitForExistence(timeout: 5), compact.wait(for: \.isHittable, toEqual: true, timeout: 5) {
            compact.tap()
            return
        }
        if !tagged.exists || !tagged.isHittable {
            let showSidebar = app.buttons.matching(NSPredicate(
                format: "label ==[c] %@ OR identifier == %@", "Show Sidebar", "ShowSidebar"
            )).firstMatch
            if showSidebar.exists && showSidebar.isHittable { showSidebar.tap() }
        }
        XCTAssertTrue(tagged.waitForExistence(timeout: 12), "The '\(name)' navigation destination is available.")
        XCTAssertTrue(tagged.wait(for: \.isHittable, toEqual: true, timeout: 8), tagged.debugDescription)
        tagged.tap()
    }

    @MainActor
    private func element(_ identifier: String, in app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: identifier).firstMatch
    }

    /// Any element whose accessibility label carries the given words.
    @MainActor
    private func labeled(_ text: String, in app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS[c] %@", text)).firstMatch
    }

    /// Any element whose accessibility label is exactly the given words.
    @MainActor
    private func labeledExactly(_ text: String, in app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", text)).firstMatch
    }

    @MainActor
    private func searchField(in app: XCUIApplication) -> XCUIElement {
        let field = app.searchFields.firstMatch
        if field.waitForExistence(timeout: 20) { return field }
        return app.textFields.firstMatch
    }

    @MainActor
    private func activityFilter(_ name: String, in app: XCUIApplication) -> XCUIElement {
        let segmented = app.segmentedControls.buttons[name]
        if segmented.waitForExistence(timeout: 12) { return segmented }
        return app.buttons.matching(NSPredicate(format: "label == %@", name)).firstMatch
    }

    /// Scrolls the frontmost sheet until the control can be tapped.
    @MainActor
    private func reveal(_ item: XCUIElement, in app: XCUIApplication,
                        file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(item.waitForExistence(timeout: 12), "The control exists.", file: file, line: line)
        for _ in 0..<8 where !item.isHittable {
            app.swipeUp()
        }
        XCTAssertTrue(item.isHittable, "The control is reachable in its sheet.", file: file, line: line)
    }

    @MainActor
    private func waitForValue(
        _ value: String, on element: XCUIElement, file: StaticString = #filePath, line: UInt = #line
    ) {
        // A single remote accessibility snapshot can outlast XCTWaiter's deadline.
        // Inspect the value returned by the snapshot, including the final one.
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: .seconds(45))
        var observed: String?
        repeat {
            observed = element.value as? String
            if observed == value { return }
            if clock.now >= deadline { break }
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.25))
        } while clock.now < deadline
        if observed != value {
            capture("Unexpected Selection State")
            XCTFail("Expected accessibility value '\(value)'.  Observed '\(observed ?? "missing")'.",
                    file: file, line: line)
        }
    }

    private enum ScrollDirection {
        case later
        case earlier
    }

    @MainActor
    private func seek(
        _ item: XCUIElement, in list: XCUIElement, direction: ScrollDirection = .later,
        file: StaticString = #filePath, line: UInt = #line
    ) {
        XCTAssertTrue(list.waitForExistence(timeout: 12), "The expected scrollable column exists.", file: file, line: line)
        func reachable() -> Bool {
            guard item.exists else { return false }
            let frame = item.frame
            guard !frame.isEmpty, !frame.isInfinite,
                  list.frame.contains(CGPoint(x: frame.midX, y: frame.midY)) else { return false }
            return item.isHittable
        }
        for _ in 0..<10 {
            if reachable() { return }
            switch direction {
            case .later: list.swipeUp()
            case .earlier: list.swipeDown()
            }
        }
        XCTAssertTrue(reachable(), "The expected item is reachable in its list.",
                      file: file, line: line)
    }
}
