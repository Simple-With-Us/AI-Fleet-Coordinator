import Foundation
import MusterKit
import XCTest

final class RefreshBudgetTests: XCTestCase {
    private let start = Date(timeIntervalSince1970: 1_797_716_520)

    func testDesignFloors() {
        XCTAssertEqual(RefreshKind.cheap.minimumInterval, 10 * 60)
        XCTAssertEqual(RefreshKind.seats.minimumInterval, 15 * 60)
        XCTAssertEqual(RefreshKind.fleetView.minimumInterval, 10 * 60)
        // The host rate-limits these, so the phone adds no floor of its own.
        XCTAssertNil(RefreshKind.server.minimumInterval)
        XCTAssertNil(RefreshKind.controls.minimumInterval)
        XCTAssertNil(RefreshKind.recall.minimumInterval)
    }

    func testFirstAttemptIsAllowedAndRecordsTheFloor() {
        var budget = RefreshBudget()
        let decision = budget.attempt(.cheap, at: start)
        XCTAssertTrue(decision.isAllowed)
        XCTAssertEqual(decision.nextAllowedAt, start.addingTimeInterval(10 * 60))
        XCTAssertEqual(budget.nextAllowed(.cheap, at: start), start.addingTimeInterval(10 * 60))
    }

    func testSecondAttemptInsideTheFloorIsRefusedWithTheNextAllowedTime() {
        var budget = RefreshBudget()
        budget.attempt(.cheap, at: start)
        let refused = budget.attempt(.cheap, at: start.addingTimeInterval(9 * 60))
        XCTAssertFalse(refused.isAllowed)
        XCTAssertEqual(refused.nextAllowedAt, start.addingTimeInterval(10 * 60))
    }

    func testFloorCountsFromTheLastAttemptNotTheLastSuccess() {
        var budget = RefreshBudget()
        budget.attempt(.cheap, at: start)
        // A refused ask is not an attempt, so it never pushes the next time away.
        budget.attempt(.cheap, at: start.addingTimeInterval(5 * 60))
        budget.attempt(.cheap, at: start.addingTimeInterval(9 * 60))
        let allowed = budget.attempt(.cheap, at: start.addingTimeInterval(10 * 60))
        XCTAssertTrue(allowed.isAllowed)
        XCTAssertEqual(allowed.nextAllowedAt, start.addingTimeInterval(20 * 60))
    }

    func testEachKindKeepsItsOwnFloor() {
        var budget = RefreshBudget()
        budget.attempt(.cheap, at: start)
        XCTAssertTrue(budget.attempt(.seats, at: start).isAllowed)
        XCTAssertTrue(budget.attempt(.fleetView, at: start).isAllowed)
        XCTAssertTrue(budget.attempt(.server, at: start).isAllowed)
        XCTAssertFalse(budget.attempt(.cheap, at: start.addingTimeInterval(60)).isAllowed)
        XCTAssertFalse(budget.attempt(.seats, at: start.addingTimeInterval(14 * 60)).isAllowed)
        XCTAssertTrue(budget.attempt(.seats, at: start.addingTimeInterval(15 * 60)).isAllowed)
        XCTAssertTrue(budget.attempt(.server, at: start.addingTimeInterval(60)).isAllowed)
    }

    func testEveryReadVerbIsARefreshKind() {
        XCTAssertEqual(
            Set(RefreshKind.allCases.map(\.rawValue)),
            ["refresh-cheap", "refresh-seats", "refresh-fleet-view", "refresh-server",
             "refresh-controls", "refresh-recall"]
        )
        // The verbs the phone's own policy already carries are read requests.
        for kind in [RefreshKind.cheap, .seats, .fleetView, .server] {
            XCTAssertEqual(ControlPolicy.classify(kind.rawValue), .readRequest)
        }
        // Controls and recall are Milestone 3 verbs the policy does not carry yet, so
        // the phone never plans one on its own.
        for kind in [RefreshKind.controls, .recall] {
            guard case .notRemote = ControlPolicy.classify(kind.rawValue) else {
                return XCTFail("\(kind.rawValue) must not be a verb this build can plan")
            }
        }
        for kind in RefreshKind.allCases {
            XCTAssertFalse(kind.title.isEmpty)
        }
    }

    func testPanelsNameTheirOwnReadVerb() {
        XCTAssertEqual(PhoneDestination.services.refreshKind, .cheap)
        XCTAssertEqual(PhoneDestination.overview.refreshKind, .cheap)
        XCTAssertEqual(PhoneDestination.seats.refreshKind, .seats)
        XCTAssertEqual(PhoneDestination.appsAndWork.refreshKind, .fleetView)
        XCTAssertEqual(PhoneDestination.controls.refreshKind, .controls)
        XCTAssertEqual(PhoneDestination.serverStatus.refreshKind, .server)
        XCTAssertEqual(PhoneDestination.operator.refreshKind, .server)
    }
}
