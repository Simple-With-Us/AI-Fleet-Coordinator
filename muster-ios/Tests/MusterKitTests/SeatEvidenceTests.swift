import MusterKit
import XCTest

final class SeatEvidenceTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_000)

    func testFreshnessUsesTheObservationAndExpiryIndependently() {
        let current = check("current", observed: -10, expires: 0)
        let stale = check("stale", observed: -20, expires: -10)
        let malformed = check("malformed", observed: -10, expires: -20)
        let future = check("future", observed: 1, expires: 10)
        let undated = check("undated", observed: nil, expires: 10)
        let noExpiry = check("no-expiry", observed: -10, expires: nil)

        XCTAssertEqual(current.freshness(at: now), .current)
        XCTAssertEqual(current.freshness(at: now.addingTimeInterval(1)), .stale)
        XCTAssertEqual(stale.freshness(at: now), .stale)
        XCTAssertEqual(malformed.freshness(at: now), .unknown)
        XCTAssertEqual(future.freshness(at: now), .futureDated)
        XCTAssertEqual(undated.freshness(at: now), .unknown)
        XCTAssertEqual(noExpiry.freshness(at: now), .unknown)
    }

    func testCoveredIsNeitherVerifiedNorMissingEvidence() {
        let checks = [
            check("covered", state: .covered),
            check("current", state: .passed),
            check("stale", state: .passed, expires: -1),
            check("unproven", state: .unproven),
            check("unknown", state: .unknown, observed: nil)
        ]
        let seat = SeatEvidenceSeat(id: "alpha", name: "Alpha", host: "Mac", checks: checks)
        let selection = SeatEvidenceSelection(seats: [seat])

        XCTAssertEqual(seat.verifiedCount(at: now), 1)
        XCTAssertEqual(selection.matches(filter: .all, at: now).map(\.check.state), checks.map(\.state))
        XCTAssertEqual(
            selection.matches(filter: .needsEvidence, at: now).map(\.check.ruleID),
            ["stale", "unproven", "unknown"]
        )
    }

    func testDriftWalkthroughTracksSeatScopeAndRuleOrder() {
        let alpha = SeatEvidenceSeat(id: "alpha", name: "Alpha", host: "Mac", checks: [
            check("permission", kind: .permissions, state: .drift),
            check("instructions", state: .drift)
        ])
        let beta = SeatEvidenceSeat(id: "beta", name: "Beta", host: "Server", checks: [
            check("instructions", state: .drift)
        ])
        let gamma = SeatEvidenceSeat(id: "gamma", name: "Gamma", host: "Server", checks: [
            check("instructions", state: .passed)
        ])
        let selection = SeatEvidenceSelection(seats: [alpha, beta, gamma], selectedIDs: ["alpha", "beta"])

        let bySeat = selection.matches(filter: .drifted, at: now)
        XCTAssertEqual(bySeat.map(\.seat.id), ["alpha", "alpha", "beta"])
        XCTAssertEqual(bySeat.map(\.check.ruleID), ["instructions", "permission", "instructions"])
        let byRule = selection.matches(filter: .drifted, at: now, orderedByRule: true)
        XCTAssertEqual(byRule.map(\.seat.id), ["alpha", "beta", "alpha"])
        XCTAssertNotEqual(byRule.first?.id, byRule.dropFirst().first?.id)
        XCTAssertEqual(SeatEvidenceKind.complianceKinds.count, 6)
        XCTAssertFalse(SeatEvidenceKind.complianceKinds.contains(.inventory))
    }

    func testHandoffSharesOnlyValidatedSubjectAndRule() {
        let reference = SeatEvidenceReviewReference(subjectID: "EXAMPLE.S", ruleID: "skills-installed")
        XCTAssertEqual(reference?.shareText, "Seat: EXAMPLE.S\nRule: skills-installed")
        XCTAssertNil(SeatEvidenceReviewReference(subjectID: "EXAMPLE", ruleID: "rule\nextra"))
        XCTAssertNil(SeatEvidenceReviewReference(subjectID: "Mac/Alpha", ruleID: "rule"))
        XCTAssertNil(SeatEvidenceReviewReference(subjectID: "EXAMPLE", ruleID: ""))
        XCTAssertNil(SeatEvidenceReviewReference(subjectID: ".", ruleID: "rule"))
    }

    func testDisconnectedSnapshotContainsNoChecks() {
        XCTAssertTrue(CompanionSnapshot.disconnected.seatEvidence.isEmpty)
    }

    func testDifferencesKeepsStaleProofOnBothSeatsAndDistinguishesUnreportedRules() {
        let alpha = SeatEvidenceSeat(id: "alpha", name: "Alpha", host: "Mac", checks: [
            check("stale", expires: -1), check("current"), check("alpha-only"),
            check("proof", required: .l2, achieved: .l1)
        ])
        let beta = SeatEvidenceSeat(id: "beta", name: "Beta", host: "Server", checks: [
            check("stale", expires: -1), check("current"), check("proof", required: .l2, achieved: .l2)
        ])
        let selection = SeatEvidenceSelection(seats: [alpha, beta])
        let grouped = SeatEvidenceComparisonRule.group(selection.matches(filter: .all, at: now))
        let differing = grouped.filter { $0.showsDifference(selectedSeatCount: 2, at: now) }

        XCTAssertEqual(grouped.map(\.id.ruleID), ["alpha-only", "current", "proof", "stale"])
        XCTAssertEqual(differing.map(\.id.ruleID), ["alpha-only", "proof", "stale"])
        XCTAssertEqual(differing.last?.matches.map(\.check.state), [.passed, .passed])
    }

    private func check(
        _ id: String, kind: SeatEvidenceKind = .instructions, state: SeatEvidenceState = .passed,
        observed: TimeInterval? = -10, expires: TimeInterval? = 10,
        required: SeatEvidenceLevel? = nil, achieved: SeatEvidenceLevel? = nil
    ) -> SeatEvidenceCheck {
        SeatEvidenceCheck(
            ruleID: id, title: id, kind: kind, state: state, source: "Test Engine",
            observedAt: observed.map { now.addingTimeInterval($0) },
            validThrough: expires.map { now.addingTimeInterval($0) },
            required: required, achieved: achieved
        )
    }
}
