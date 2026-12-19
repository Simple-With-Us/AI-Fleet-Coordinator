import Foundation
import MusterKit
import XCTest

final class ReadingFreshnessTests: XCTestCase {
    private let collected = Date(timeIntervalSince1970: 1_797_716_520) // Dec 19, 2026 3:42 PM in Chicago
    private let now = Date(timeIntervalSince1970: 1_797_716_520 + 600)

    func testReportIsCurrentInsideItsOwnWindow() {
        let freshness = ReadingFreshness(collectedAt: collected, validFor: 45 * 60)
        XCTAssertTrue(freshness.isCurrent(at: collected))
        XCTAssertTrue(freshness.isCurrent(at: collected.addingTimeInterval(45 * 60)))
        XCTAssertFalse(freshness.isStale(at: now))
        XCTAssertEqual(freshness.expiresAt, collected.addingTimeInterval(45 * 60))
    }

    func testReportIsStaleOneSecondPastItsWindow() {
        let freshness = ReadingFreshness(collectedAt: collected, validFor: 45 * 60)
        XCTAssertFalse(freshness.isCurrent(at: collected.addingTimeInterval(45 * 60 + 1)))
        XCTAssertTrue(freshness.isStale(at: collected.addingTimeInterval(45 * 60 + 1)))
        XCTAssertEqual(freshness.age(at: now), 600, accuracy: 0.001)
    }

    func testFutureDatedAndWindowlessReportsAreNeverCurrent() {
        XCTAssertTrue(ReadingFreshness(collectedAt: collected, validFor: 45 * 60)
            .isStale(at: collected.addingTimeInterval(-1)))
        XCTAssertTrue(ReadingFreshness(collectedAt: collected, validFor: 0).isStale(at: collected))
        XCTAssertTrue(ReadingFreshness(collectedAt: collected, validFor: -1).isStale(at: collected))
        XCTAssertTrue(ReadingFreshness(collectedAt: collected, validFor: .infinity).isStale(at: collected))
    }

    func testServerAndMacSourcesKeepIndependentWindows() {
        XCTAssertEqual(PublishedReadings.freshnessWindow(host: "server", source: "server-status"), 45 * 60)
        XCTAssertEqual(PublishedReadings.freshnessWindow(host: "mac", source: "place-summary"), 15 * 60)
        XCTAssertEqual(PublishedReadings.freshnessWindow(host: "server", source: "eavesdropper-status"), 5 * 60)
        // A source that does not belong to that host has no window at all.
        XCTAssertNil(PublishedReadings.freshnessWindow(host: "mac", source: "server-status"))
        XCTAssertNil(PublishedReadings.freshnessWindow(host: "server", source: "place-summary"))
        XCTAssertNil(PublishedReadings.freshnessWindow(host: "mac", source: "not-a-source"))
    }

    func testStampCarriesTheWindowIntoTheFreshness() {
        let stamp = ObservationStamp(collectedAt: collected, validFor: 15 * 60, generation: "g")
        XCTAssertEqual(ReadingFreshness(stamp), ReadingFreshness(collectedAt: collected, validFor: 15 * 60))
        XCTAssertNil(ReadingFreshness(nil))
    }

    func testUpdatedTimeIsTwelveHourChicagoWithNoZoneLabel() {
        XCTAssertEqual(ReadingClock.time(collected), "3:42 PM")
        XCTAssertEqual(ReadingFreshness(collectedAt: collected, validFor: 60).updatedText, "Updated 3:42 PM")
    }

    func testUpdatedTimeHandlesMidnightNoonAndDaylightSaving() {
        XCTAssertEqual(ReadingClock.time(Date(timeIntervalSince1970: 1_797_660_420)), "12:07 AM")
        XCTAssertEqual(ReadingClock.time(Date(timeIntervalSince1970: 1_797_703_200)), "12:00 PM")
        // July is Central Daylight Time, and the label still carries no zone.
        XCTAssertEqual(ReadingClock.time(Date(timeIntervalSince1970: 1_783_173_900)), "9:05 AM")
    }
}
