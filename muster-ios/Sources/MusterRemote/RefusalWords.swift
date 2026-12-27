import Foundation

// MARK: - The spec's refusal words (spec sections 8, 12, 13, 15)

/// Every `errorCode` the helper answers with (spec section 15). The raw word is the
/// contract; unknown future codes decode as their own string and are never silently
/// folded into a known case.
public enum MusterErrorCode: String, CaseIterable, Sendable {
    case helperKeyMissing = "helper_key_missing"
    case pinUnsafe = "pin_unsafe"
    case badCommand = "bad_command"
    case modeNotAllowed = "mode_not_allowed"
    case inputTooLarge = "input_too_large"
    case badInput = "bad_input"
    case rateLimited = "rate_limited"
    case stateUnsafe = "state_unsafe"
    case noTrustList = "no_trust_list"
    case fieldMismatch = "field_mismatch"
    case unknownDevice = "unknown_device"
    case badSignature = "bad_signature"
    case clockUnsynced = "clock_unsynced"
    case windowTooLong = "window_too_long"
    case notYetValid = "not_yet_valid"
    case expired
    case actionBusy = "action_busy"
    case trustListChanged = "trust_list_changed"
    case ledgerCorrupt = "ledger_corrupt"
    case replayedNonce = "replayed_nonce"
    case planMismatch = "plan_mismatch"
    case planRefused = "plan_refused"
    case internalError = "internal_error"
    case chainRefused = "chain_refused"
}

/// The `reason` of a `plan_refused` (spec sections 4 and 15): the planner's own
/// `error_code` when it gives one, else one of three fixed words. A closed list.
public enum MusterPlanRefusalReason: String, CaseIterable, Sendable {
    case updateBusy = "update_busy"
    case authorizationUnavailable = "authorization_unavailable"
    case updateRouteUnavailable = "update_route_unavailable"
    case updateExecutableUnavailable = "update_executable_unavailable"
    case unitStatusUnavailable = "unit_status_unavailable"
    case unitStatusInvalid = "unit_status_invalid"
    case unitUnavailable = "unit_unavailable"
    case unitTypeUnsupported = "unit_type_unsupported"
    case updateRouteChanged = "update_route_changed"
    case receiptContextMismatch = "receipt_context_mismatch"
    case receiptContextUnavailable = "receipt_context_unavailable"
    case allowlistMiss = "allowlist_miss"
    case reportStale = "report_stale"
    case revisionStale = "revision_stale"
}

/// The `reason` of a `chain_refused` (spec sections 8, 12, 15). Under version 5 as
/// frozen, a rule C entry is refused `reopen_unavailable` (vector T23); the
/// proposal-only reasons of the OPEN rule C conditions are listed for completeness
/// and are never produced by this package.
public enum MusterChainRefusalReason: String, CaseIterable, Sendable {
    case versionGap = "version_gap"
    case previousHash = "previous_hash"
    case ownerKey = "owner_key"
    case historyHash = "history_hash"
    case ownerSignature = "owner_signature"
    case duplicateDevice = "duplicate_device"
    case countersignature
    case closedRule = "closed_rule"
    case firstRule = "first_rule"
    case servicesChanged = "services_changed"
    case serverKeysRemoved = "server_keys_removed"
    case reopenUnavailable = "reopen_unavailable"
    // OPEN proposal (spec section 17A); never produced under version 5 as frozen.
    case reopenUnrecorded = "reopen_unrecorded"
    case reopenTag = "reopen_tag"
    case reopenDevice = "reopen_device"
}

/// The outcomes of a signed result (spec section 13).
public enum MusterOutcome: String, CaseIterable, Sendable {
    case done
    case submitted
    case failed
    case unknown
    case planned
}

/// A typed refusal the way the phone sees one: the code, the verified flag, and the
/// `plan_refused` or `chain_refused` reason when the code carries one.
public struct MusterRefusal: Error, Equatable, Sendable {

    public let errorCode: MusterErrorCode
    public let reason: String?
    public let verified: Bool

    public init(errorCode: MusterErrorCode, reason: String? = nil, verified: Bool = false) {
        self.errorCode = errorCode
        self.reason = reason
        self.verified = verified
    }

    public var planRefusalReason: MusterPlanRefusalReason? {
        errorCode == .planRefused ? MusterPlanRefusalReason(rawValue: reason ?? "") : nil
    }

    public var chainRefusalReason: MusterChainRefusalReason? {
        errorCode == .chainRefused ? MusterChainRefusalReason(rawValue: reason ?? "") : nil
    }
}

/// How the phone reads a result (spec sections 13 and 15). `unknown` reads as
/// "Started;  result not known"; `submitted` as "Started;  the service finishes it".
extension MusterOutcome {
    public var readsAsRan: Bool {
        switch self {
        case .done, .submitted, .planned: return true
        case .failed, .unknown: return false
        }
    }
}
