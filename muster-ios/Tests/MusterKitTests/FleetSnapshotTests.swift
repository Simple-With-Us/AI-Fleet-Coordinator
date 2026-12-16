import MusterKit
import XCTest

final class FleetSnapshotTests: XCTestCase {
    func testDisconnectedStateDoesNotImplyHealthOrShowReadings() {
        let snapshot = FleetSnapshot.disconnected
        XCTAssertFalse(snapshot.isSample)
        XCTAssertEqual(snapshot.mac, .unavailable)
        XCTAssertEqual(snapshot.server, .unavailable)
        XCTAssertTrue(snapshot.services.isEmpty)
        XCTAssertTrue(snapshot.seats.isEmpty)
    }

    #if DEBUG
    func testSampleUsesSyntheticRowsAndSeparatesUnavailableFromAttention() {
        let sample = FleetSnapshot.sample
        XCTAssertTrue(sample.isSample)
        XCTAssertEqual(sample.mac, .healthy)
        XCTAssertEqual(sample.server, .attention)
        XCTAssertEqual(sample.services.map(\.state), [.healthy, .attention])
        XCTAssertEqual(sample.seats.map(\.state), [.healthy, .unavailable])
        XCTAssertTrue((sample.seats + sample.services).allSatisfy { $0.title.hasPrefix("Sample ") })
    }
    #endif
}
