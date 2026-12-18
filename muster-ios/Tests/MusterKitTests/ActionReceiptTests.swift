import Foundation
import XCTest
@testable import MusterKit

final class ActionReceiptTests: XCTestCase {
    private let approvedAt = Date(timeIntervalSince1970: 1_800_000_000)
    private let binding = ActionReceiptBinding(
        id: "original-request", offerID: "unit/unit-status/restart", host: "server", planHash: "reviewed-hash"
    )

    func testInterruptedResultCannotBeRetargetedOrSettledFromATimerReading() {
        var receipt = makeReceipt(source: .host)
        receipt.markOutcomeUnknown()
        let newReading = observation(generation: "205", offset: 4)
        XCTAssertTrue(receipt.recordObservation(newReading, source: .host))
        XCTAssertEqual(receipt.outcome, .unknown)
        XCTAssertTrue(receipt.isPending)
        XCTAssertNil(receipt.reportedResultAt)

        for mismatched in [
            changedBinding(id: "different-request"),
            changedBinding(offerID: "unit/unit-status/start"),
            changedBinding(host: "mac"),
            changedBinding(planHash: "changed-hash")
        ] {
            XCTAssertFalse(receipt.recordVerifiedResult(VerifiedActionResult(
                binding: mismatched, outcome: .completed, reportedAt: approvedAt.addingTimeInterval(2)
            )))
            XCTAssertEqual(receipt.outcome, .unknown)
        }
        let result = VerifiedActionResult(
            binding: binding, outcome: .completed, reportedAt: approvedAt.addingTimeInterval(2)
        )
        XCTAssertTrue(receipt.recordVerifiedResult(result))
        XCTAssertEqual(receipt.id, binding.id)
        XCTAssertEqual(receipt.observation, newReading)
        XCTAssertFalse(receipt.isPending)
        receipt.markOutcomeUnknown()
        XCTAssertEqual(receipt.outcome, .completed)
    }

    func testSubmissionAndCompletionAreDistinctWithoutAnObservation() throws {
        var receipt = makeReceipt(source: .fixture)
        XCTAssertFalse(receipt.recordVerifiedResult(VerifiedActionResult(
            binding: binding, outcome: .completed, reportedAt: approvedAt.addingTimeInterval(1)
        )))
        XCTAssertTrue(receipt.recordFixtureOutcome(.submitted, at: approvedAt.addingTimeInterval(1)))
        XCTAssertTrue(receipt.isPending)
        XCTAssertNil(receipt.observation)
        receipt = try roundTrip(receipt)
        XCTAssertEqual(receipt.outcome, .submitted)
        XCTAssertTrue(receipt.recordFixtureOutcome(.completed, at: approvedAt.addingTimeInterval(5)))
        XCTAssertFalse(receipt.isPending)
        XCTAssertNil(receipt.observation)
        XCTAssertEqual(try roundTrip(receipt), receipt)
    }

    func testDurableRefusalSettlesTheOriginalPendingReceipt() throws {
        var receipt = makeReceipt(source: .fixture)
        receipt.markOutcomeUnknown()
        receipt = try roundTrip(receipt)
        XCTAssertTrue(receipt.recordFixtureOutcome(.refused, at: approvedAt.addingTimeInterval(1)))
        receipt = try roundTrip(receipt)
        XCTAssertEqual(receipt.id, binding.id)
        XCTAssertEqual(receipt.outcome, .refused)
        XCTAssertFalse(receipt.isPending)
        XCTAssertNil(receipt.observation)
        XCTAssertFalse(receipt.recordFixtureOutcome(.completed, at: approvedAt.addingTimeInterval(2)))
        XCTAssertEqual(receipt.outcome, .refused)
    }

    func testObservationRejectsStaleWrongSourceOrWrongSubjectEvidence() {
        var receipt = makeReceipt(source: .fixture)
        XCTAssertFalse(receipt.recordObservation(observation(generation: "204", offset: -3), source: .fixture))
        XCTAssertFalse(receipt.recordObservation(observation(generation: "205", offset: 1), source: .host))
        XCTAssertFalse(receipt.recordObservation(
            observation(subjectID: "unit-app", generation: "205", offset: 1), source: .fixture
        ))
        XCTAssertTrue(receipt.recordObservation(observation(generation: "205", offset: 1), source: .fixture))
        XCTAssertFalse(receipt.recordObservation(observation(generation: "205", offset: 3), source: .fixture))
        XCTAssertFalse(receipt.recordObservation(observation(generation: "206", offset: 0.5), source: .fixture))
        XCTAssertTrue(receipt.recordObservation(observation(generation: "206", offset: 3), source: .fixture))
        XCTAssertEqual(receipt.observation?.generation, "206")
    }

    func testSearchUsesTitleTargetHostAndOutcomeWithoutSearchingThePlanHash() {
        var receipt = makeReceipt(source: .fixture)
        receipt.markOutcomeUnknown()
        XCTAssertTrue(receipt.matches(" timer UNKNOWN server "))
        XCTAssertTrue(receipt.matches("unit-status"))
        XCTAssertTrue(receipt.matches(" "))
        XCTAssertFalse(receipt.matches("timer completed"))
        XCTAssertFalse(receipt.matches("reviewed-hash"))
    }

    private func roundTrip(_ receipt: ActionReceipt) throws -> ActionReceipt {
        try JSONDecoder().decode(ActionReceipt.self, from: JSONEncoder().encode(receipt))
    }

    private func makeReceipt(source: ActionReceipt.Source) -> ActionReceipt {
        ActionReceipt(
            binding: binding, title: "Restart Reporting Timer", subjectID: "unit-status",
            source: source, createdAt: approvedAt
        )
    }

    private func changedBinding(
        id: String? = nil, offerID: String? = nil, host: String? = nil, planHash: String? = nil
    ) -> ActionReceiptBinding {
        ActionReceiptBinding(
            id: id ?? binding.id, offerID: offerID ?? binding.offerID,
            host: host ?? binding.host, planHash: planHash ?? binding.planHash
        )
    }

    private func observation(subjectID: String = "unit-status", generation: String, offset: TimeInterval) -> ActionObservation {
        ActionObservation(
            receiptID: binding.id, host: binding.host, subjectID: subjectID, generation: generation,
            observedAt: approvedAt.addingTimeInterval(offset), state: .running
        )
    }
}
