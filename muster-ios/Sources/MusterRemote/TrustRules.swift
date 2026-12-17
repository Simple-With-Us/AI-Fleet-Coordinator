import Foundation

// MARK: - Trust-list acceptance rules (spec section 8)

/// The outcome of walking one chain step.
public enum TrustChainStep: Equatable, Sendable {
    case accepted
    case refused(reason: MusterChainRefusalReason, entry: SignedTrustList)
}

/// The context every verifier reads afresh for each verification: the pin and the
/// owner history (spec sections 8 and 10).
public struct OwnerTrustContext: Sendable {
    public let pin: OwnerPin
    public let history: OwnerHistory

    public init(pin: OwnerPin, history: OwnerHistory) throws {
        try history.validate(against: pin)
        self.pin = pin
        self.history = history
    }
}

/// The acceptance rules of spec section 8, applied by every verifier walking the
/// chain from the version it holds, or from version 1 when it holds nothing.
///
/// Checks 1 to 7 run first, in order, and stop at the first that fails; then the one
/// rule that applies. Rule C is refused `reopen_unavailable` under version 5 as
/// frozen (vector T23): the reopen machinery is OPEN (spec section 17A) and gates
/// Milestone 5.
public struct TrustChainVerifier: Sendable {

    public let context: OwnerTrustContext

    public init(context: OwnerTrustContext) {
        self.context = context
    }

    /// Verifies one entry against the list the verifier holds (or nothing).
    public func verify(entry: SignedTrustList, held: SignedTrustList?) -> TrustChainStep {
        // Check 1: version.
        let expectedVersion = (held?.body.version ?? 0) + 1
        guard entry.body.version == expectedVersion else {
            return .refused(reason: .versionGap, entry: entry)
        }
        // Check 2: previous hash.
        if let held {
            guard entry.body.previousSHA256 == held.bodyHashHex else {
                return .refused(reason: .previousHash, entry: entry)
            }
        } else {
            guard entry.body.previousSHA256 == nil else {
                return .refused(reason: .firstRule, entry: entry)
            }
        }
        // Check 3: the owner key the history assigns, and the pinned body hash of a
        // closed history line.
        guard let assignedKey = context.history.assignedKey(forVersion: entry.body.version) else {
            return .refused(reason: .ownerKey, entry: entry)
        }
        guard entry.body.ownerKey == assignedKey else {
            return .refused(reason: .ownerKey, entry: entry)
        }
        if let pinnedHash = context.history.toSHA256(forVersion: entry.body.version) {
            guard entry.bodyHashHex == pinnedHash else {
                return .refused(reason: .historyHash, entry: entry)
            }
        }
        // Check 4: the owner signature verifies with the key the history assigns,
        // never with the entry's own `ownerKey` field.
        let bodyBytes: [UInt8]
        do {
            bodyBytes = try MusterMessagePrefix.trustList + entry.canonicalBodyBytes()
        } catch {
            return .refused(reason: .ownerSignature, entry: entry)
        }
        guard P256Verifier.verify(
            signatureBase64url: entry.ownerSignature,
            key: assignedKey,
            over: bodyBytes
        ) else {
            return .refused(reason: .ownerSignature, entry: entry)
        }
        // Check 5: no two devices share a deviceId.
        let deviceIds = entry.body.devices.map(\.deviceId)
        guard Set(deviceIds).count == deviceIds.count else {
            return .refused(reason: .duplicateDevice, entry: entry)
        }
        // Check 6: no two countersignatures name one device.
        let countersignerIds = entry.countersignatures.map(\.deviceId)
        guard Set(countersignerIds).count == countersignerIds.count else {
            return .refused(reason: .countersignature, entry: entry)
        }
        // Check 7: `closed` is true exactly when there is no device.
        guard entry.body.closed == entry.body.devices.isEmpty else {
            return .refused(reason: .closedRule, entry: entry)
        }
        // Check 8: exactly one rule applies.
        return applyRule(entry: entry, held: held)
    }

    private func applyRule(entry: SignedTrustList, held: SignedTrustList?) -> TrustChainStep {
        if held == nil {
            // Rule First: nothing is held.
            // Not closed, no countersignatures, `reopenTag` null.
            guard !entry.body.closed, entry.countersignatures.isEmpty, entry.body.reopenTag == nil else {
                return .refused(reason: .firstRule, entry: entry)
            }
            return .accepted
        }
        let heldList = held!
        if entry.body.closed {
            // Rule B: close.
            // No countersignatures and `reopenTag` null.
            guard entry.countersignatures.isEmpty, entry.body.reopenTag == nil else {
                return .refused(reason: .closedRule, entry: entry)
            }
            // Every services value equal to the previous one or null.
            guard !entry.body.services.serviceChanged(since: heldList.body.services) else {
                return .refused(reason: .servicesChanged, entry: entry)
            }
            // If the previous list named a server key, this one still names one.
            guard !removesServerKeys(previous: heldList.body.services, next: entry.body.services) else {
                return .refused(reason: .serverKeysRemoved, entry: entry)
            }
            return .accepted
        }
        if !heldList.body.closed {
            // Rule A: normal change.
            // `reopenTag` null.
            guard entry.body.reopenTag == nil else {
                return .refused(reason: .firstRule, entry: entry)
            }
            // At least one countersignature, every one verifying with the approval
            // key of a device on the previous list.
            guard !entry.countersignatures.isEmpty else {
                return .refused(reason: .countersignature, entry: entry)
            }
            let bodyBytes: [UInt8]
            do {
                bodyBytes = try MusterMessagePrefix.countersignature + entry.canonicalBodyBytes()
            } catch {
                return .refused(reason: .countersignature, entry: entry)
            }
            for countersignature in entry.countersignatures {
                guard let device = heldList.body.devices.first(where: { $0.deviceId == countersignature.deviceId }),
                      P256Verifier.verify(
                        signatureBase64url: countersignature.signature,
                        key: device.approvalKey,
                        over: bodyBytes
                      ) else {
                    return .refused(reason: .countersignature, entry: entry)
                }
            }
            // If the previous list named a server key, this one still names one
            // (v5.3, section 17A item A8).
            guard !removesServerKeys(previous: heldList.body.services, next: entry.body.services) else {
                return .refused(reason: .serverKeysRemoved, entry: entry)
            }
            return .accepted
        }
        // Rule C: reopen. Something is held, the previous list is closed, and this
        // one is not. Under version 5 as frozen, every verifier refuses a rule C
        // entry `reopen_unavailable`, a non-final reason (vector T23; the machinery
        // is OPEN in section 17A and gates Milestone 5).
        return .refused(reason: .reopenUnavailable, entry: entry)
    }

    private func removesServerKeys(
        previous: TrustListServices,
        next: TrustListServices
    ) -> Bool {
        let previousNames = previous.key(.serverHelper) != nil || previous.key(.serverPublisher) != nil
        let nextNames = next.key(.serverHelper) != nil || next.key(.serverPublisher) != nil
        return previousNames && !nextNames
    }

    /// Verifies a whole chain against the held list. The helper accepts the whole
    /// request or none of it; the walk stops at the first failing check.
    public func verifyChain(_ chain: [SignedTrustList], held: SignedTrustList?) -> TrustChainStep {
        var current = held
        for entry in chain {
            switch verify(entry: entry, held: current) {
            case .accepted:
                current = entry
            case .refused(let reason, let entry):
                return .refused(reason: reason, entry: entry)
            }
        }
        return .accepted
    }

    /// Whether a stored list is signed by the current owner key (spec sections 10
    /// and 12, Y2): its owner key is the one the history assigns, its version's
    /// pinned hash matches when one exists, and its owner signature verifies.
    public func isSignedByCurrentKey(_ entry: SignedTrustList) -> Bool {
        guard let assignedKey = context.history.assignedKey(forVersion: entry.body.version),
              assignedKey == context.pin.ownerKey,
              entry.body.ownerKey == assignedKey else {
            return false
        }
        if let pinnedHash = context.history.toSHA256(forVersion: entry.body.version) {
            guard entry.bodyHashHex == pinnedHash else { return false }
        }
        let bodyBytes: [UInt8]
        do {
            bodyBytes = try MusterMessagePrefix.trustList + entry.canonicalBodyBytes()
        } catch {
            return false
        }
        return P256Verifier.verify(
            signatureBase64url: entry.ownerSignature,
            key: assignedKey,
            over: bodyBytes
        )
    }
}
