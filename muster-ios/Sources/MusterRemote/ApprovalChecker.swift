import Foundation

// MARK: - The approval check order (spec section 12, Y2 to Y9)

/// The stored-list state an approval is checked against. `signedByCurrentKey` is
/// whether the stored list verifies under the current pin and history (Y2); a
/// pre-rotation list is `no_trust_list` for approvals.
public enum StoredTrustState: Equatable, Sendable {
    case none
    case held(list: SignedTrustList, signedByCurrentKey: Bool)
}

/// What the command line named and the helper knows when it checks an approval:
/// the host, verb and target of the request, the clock, the ledger, and the plan
/// hash the helper's own planner built (Y9).
public struct ApprovalCheckInput: Equatable, Sendable {
    public let host: String
    public let action: String
    public let target: String
    /// The helper's clock, seconds with subsecond precision, read once at Y6.  The
    /// helper compares the true instant, so a whole-second value here could accept an
    /// approval the helper already refuses as expired.
    public let now: Double
    /// The adjtimex state (Y6): a read-only check the phone cannot run itself, so
    /// the caller supplies it.
    public let clockSynced: Bool
    /// The approval nonces on the ledger (Y8a).
    public let ledgerNonces: Set<String>
    /// The plan SHA-256 the helper's own plan hashes to (Y9).
    public let helperPlanSHA256: String

    public init(
        host: String,
        action: String,
        target: String,
        now: Double,
        clockSynced: Bool = true,
        ledgerNonces: Set<String> = [],
        helperPlanSHA256: String
    ) {
        self.host = host
        self.action = action
        self.target = target
        self.now = now
        self.clockSynced = clockSynced
        self.ledgerNonces = ledgerNonces
        self.helperPlanSHA256 = helperPlanSHA256
    }
}

/// The outcome of the check order. The phone reads a refusal by its code and the
/// `verified` fact: spec section 15's What The Phone Does Next.
public enum ApprovalOutcome: Equatable, Sendable {
    case accepted
    case refused(MusterErrorCode)
}

/// The helper's check order for `server ... --yes`, as a pure function. The order is
/// the contract (spec section 12): Y2, Y3, Y4, Y5, Y6, then the ledger at Y8a and
/// the plan hash at Y9, which runs after the nonce is spent.
public struct ApprovalChecker: Sendable {

    public init() {}

    public func check(
        _ approval: Approval,
        stored: StoredTrustState,
        input: ApprovalCheckInput
    ) -> ApprovalOutcome {
        // P3 remainder: the two nonces must differ.
        guard approval.approvalNonce != approval.jobNonce else {
            return .refused(.badInput)
        }
        // Y2: a list is held, and it is signed by the current owner key.
        guard case .held(let list, let signedByCurrentKey) = stored, signedByCurrentKey else {
            return .refused(.noTrustList)
        }
        // Y3: host, action and target equal the command's.
        guard approval.host == input.host,
              approval.action == input.action,
              approval.target == input.target else {
            return .refused(.fieldMismatch)
        }
        // Y4: the device is on the stored list, and the list is not closed.
        guard !list.body.closed,
              let device = list.body.devices.first(where: { $0.deviceId == approval.deviceId }) else {
            return .refused(.unknownDevice)
        }
        // Y5: the signature by that device's approval key. From here the fields are
        // verified. Strict base64url and DER decoding first, so a stray trailing bit
        // or a `=` fails here; a high-S signature is accepted.
        guard approval.verifySignature(with: device.approvalKey) else {
            return .refused(.badSignature)
        }
        // Y6: the clock, then the window, compared exactly with no grace:
        // `expiresAt` later than `issuedAt` and at most 120 seconds after it;
        // `issuedAt` at most 60 seconds after `now`; `now` not later than
        // `expiresAt`. `now` equal to `expiresAt` is accepted, and so is `issuedAt`
        // equal to `now` + 60.
        guard input.clockSynced else {
            return .refused(.clockUnsynced)
        }
        let issued = approval.issuedAt.secondsSinceEpoch
        let expires = approval.expiresAt.secondsSinceEpoch
        guard expires > issued, expires - issued <= 120 else {
            return .refused(.windowTooLong)
        }
        guard Double(issued) <= input.now + 60 else {
            return .refused(.notYetValid)
        }
        guard input.now <= Double(expires) else {
            return .refused(.expired)
        }
        // Y8a: the ledger. The key is the approvalNonce alone; the same nonce from
        // another device or another job is `replayed_nonce`.
        guard !input.ledgerNonces.contains(approval.approvalNonce) else {
            return .refused(.replayedNonce)
        }
        // Y9: the helper's own plan, built afresh, must hash to the approved hash.
        guard approval.planSHA256 == input.helperPlanSHA256 else {
            return .refused(.planMismatch)
        }
        return .accepted
    }
}
