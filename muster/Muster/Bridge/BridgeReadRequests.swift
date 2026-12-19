import Foundation
import MusterRemote

// The Mac answering the phone's read requests (design section 2, Read Requests and Mac Read
// Budgets).
//
// Milestone 1 has two verbs: `refresh-seats` and `refresh-cheap` (services, listener files,
// place summary). Only such an explicit request counts as the owner asking: not the phone's
// ETag poll, a widget refresh, Background App Refresh, or anything the hub reports.
//
// The budgets are the design's, and a refused ask changes nothing: no nonce is spent, no
// attempt time moves, and the caller is told why in one stable code.
//
// MusterRemote has no read-request document type yet, so this file does not decode a hub blob
// and does not check a device signature: it decides on an ask that has already been verified
// and opened, and it still refuses any device that is not on the applied trust list. The gap is
// recorded in the lane's report.

/// A read verb the bridge answers.
enum BridgeReadVerb: String, CaseIterable, Sendable {
    case refreshCheap = "refresh-cheap"
    case refreshSeats = "refresh-seats"
}

/// One verified ask: what the phone asked for, from which device, under which nonce and
/// between which times.
struct BridgeReadAsk: Equatable, Sendable {
    let verb: String
    let deviceId: String
    let nonce: String
    let issuedAt: Date
    let expiresAt: Date
}

/// Why an ask was refused. One stable code per reason; the phone shows its own words for it.
enum BridgeReadRefusal: String, Equatable, Sendable {
    case bridgeOff = "bridge_off"
    case unknownDevice = "unknown_device"
    case unknownVerb = "unknown_verb"
    case expired = "expired"
    case replayed = "replayed"
    case cheapTooSoon = "cheap_too_soon"
    case seatsTooSoon = "seats_too_soon"
    case seatsReadsSpent = "seats_reads_spent"
}

/// What the bridge did with an ask.
enum BridgeReadOutcome: Equatable, Sendable {
    case accepted(BridgeReadVerb)
    case refused(BridgeReadRefusal)
}

/// What the budgets remember between asks.
struct BridgeReadBudgetState: Equatable, Sendable {
    /// The last `refresh-cheap` attempt, successful or not.
    var lastCheapAttemptAt: Date?
    /// The last `refresh-seats` attempt, successful or not.
    var lastSeatsAttemptAt: Date?
    /// How many seat reads the accepted `refresh-seats` ask may still spend.
    var seatsReadsLeft = 0
    /// The nonces already spent, oldest first.
    var seenNonces: [String] = []

    /// The most nonces kept, so a busy day cannot grow the list without end.
    static let maximumNonces = 512
}

/// Decides each ask against the design's budgets.
struct BridgeReadRequests {
    private(set) var state: BridgeReadBudgetState

    init(state: BridgeReadBudgetState = BridgeReadBudgetState()) {
        self.state = state
    }

    /// Decides one ask. A refusal leaves `state` exactly as it was.
    ///
    /// - Parameters:
    ///   - isEnabled: the bridge's own switch. Off means every ask is refused.
    ///   - knownDeviceIds: the devices on the applied trust list.
    mutating func handle(
        _ ask: BridgeReadAsk, now: Date, isEnabled: Bool, knownDeviceIds: Set<String>
    ) -> BridgeReadOutcome {
        guard isEnabled else { return .refused(.bridgeOff) }
        guard knownDeviceIds.contains(ask.deviceId) else { return .refused(.unknownDevice) }
        guard now <= ask.expiresAt else { return .refused(.expired) }
        guard let verb = BridgeReadVerb(rawValue: ask.verb) else { return .refused(.unknownVerb) }
        guard !state.seenNonces.contains(ask.nonce) else { return .refused(.replayed) }

        switch verb {
        case .refreshCheap:
            if let last = state.lastCheapAttemptAt,
               now.timeIntervalSince(last) < BridgeBudgets.cheapMinimumInterval {
                return .refused(.cheapTooSoon)
            }
            state.lastCheapAttemptAt = now
        case .refreshSeats:
            if let last = state.lastSeatsAttemptAt,
               now.timeIntervalSince(last) < BridgeBudgets.seatsMinimumInterval {
                return .refused(.seatsTooSoon)
            }
            state.lastSeatsAttemptAt = now
            state.seatsReadsLeft = BridgeBudgets.seatsReadsPerAsk
        }
        spend(ask.nonce)
        return .accepted(verb)
    }

    /// Spends one of the seat reads the accepted `refresh-seats` ask granted.
    ///
    /// False means the ask has spent its four reads, or that no seats ask was accepted.
    mutating func consumeSeatsRead() -> Bool {
        guard state.seatsReadsLeft > 0 else { return false }
        state.seatsReadsLeft -= 1
        return true
    }

    private mutating func spend(_ nonce: String) {
        state.seenNonces.append(nonce)
        if state.seenNonces.count > BridgeReadBudgetState.maximumNonces {
            state.seenNonces.removeFirst(state.seenNonces.count - BridgeReadBudgetState.maximumNonces)
        }
    }
}

extension BridgeReadRequests {
    /// The budgets as the app saved them.
    init(settings: BridgeSettings) {
        self.init(state: BridgeReadBudgetState(
            lastCheapAttemptAt: settings.lastCheapAttemptAt,
            lastSeatsAttemptAt: settings.lastSeatsAttemptAt,
            seatsReadsLeft: settings.seatsReadsLeft))
    }

    /// The settings with these budgets written back.
    func applied(to settings: BridgeSettings) -> BridgeSettings {
        var updated = settings
        updated.lastCheapAttemptAt = state.lastCheapAttemptAt
        updated.lastSeatsAttemptAt = state.lastSeatsAttemptAt
        updated.seatsReadsLeft = state.seatsReadsLeft
        return updated
    }
}
