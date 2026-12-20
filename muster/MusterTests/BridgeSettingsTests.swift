import XCTest

/// The bridge's own settings: off until the owner turns it on, https only, and a round trip
/// through the store.
final class BridgeSettingsTests: XCTestCase {
    private func suite() -> UserDefaults {
        UserDefaults(suiteName: "muster-bridge-settings-\(UUID().uuidString)")!
    }

    func testTheBridgeIsOffUntilTheOwnerTurnsItOn() {
        let settings = BridgeSettingsStore(defaults: suite()).load()
        XCTAssertFalse(settings.isEnabled)
        XCTAssertEqual(settings.hubURLText, "")
        XCTAssertNil(settings.hubURL)
        XCTAssertNil(settings.lastPublishAt)
        XCTAssertNil(settings.lastCheapAttemptAt)
        XCTAssertNil(settings.lastSeatsAttemptAt)
        XCTAssertNil(settings.lastFleetViewAttemptAt)
        XCTAssertEqual(settings.seatsReadsLeft, 0)
    }

    func testTheHubAddressIsAcceptedOnlyOverHTTPS() {
        var settings = BridgeSettings()
        settings.hubURLText = "https://muster.example.com"
        XCTAssertEqual(settings.hubURL?.absoluteString, "https://muster.example.com")
        settings.hubURLText = "http://muster.example.com"
        XCTAssertNil(settings.hubURL, "a plain http address would put a sealed reading in the clear")
        settings.hubURLText = "  https://muster.example.com/base  "
        XCTAssertEqual(settings.hubURL?.host, "muster.example.com")
        settings.hubURLText = "not an address"
        XCTAssertNil(settings.hubURL)
        settings.hubURLText = ""
        XCTAssertNil(settings.hubURL)
    }

    func testSettingsRoundTripThroughTheStore() {
        let store = BridgeSettingsStore(defaults: suite())
        var settings = BridgeSettings()
        settings.isEnabled = true
        settings.hubURLText = "https://muster.example.com"
        settings.lastPublishAt = Date(timeIntervalSince1970: 1_795_000_000)
        settings.lastCheapAttemptAt = Date(timeIntervalSince1970: 1_794_999_000)
        settings.lastSeatsAttemptAt = Date(timeIntervalSince1970: 1_794_998_000)
        settings.lastFleetViewAttemptAt = Date(timeIntervalSince1970: 1_794_997_000)
        settings.seatsReadsLeft = 3
        store.save(settings)
        XCTAssertEqual(store.load(), settings)
    }
}
