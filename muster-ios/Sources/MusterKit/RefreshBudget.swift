import Foundation

/// The read verbs the phone may ask a host for, each with the floor the design gives it.
///
/// A read request is one tap and changes no machine.  The floor is counted from the
/// last attempt, so a refused ask never pushes the next allowed time further away.
public enum RefreshKind: String, CaseIterable, Sendable {
    case cheap = "refresh-cheap"
    case seats = "refresh-seats"
    case fleetView = "refresh-fleet-view"
    case server = "refresh-server"
    case controls = "refresh-controls"
    case recall = "refresh-recall"

    public var title: String {
        switch self {
        case .cheap: return "Check The Mac Now"
        case .seats: return "Refresh Seats"
        case .fleetView: return "Refresh Apps And Work"
        case .server: return "Check The Server Now"
        case .controls: return "Refresh Controls"
        case .recall: return "Refresh Recall"
        }
    }

    /// The shortest time between two attempts.  Nil means the host enforces its own
    /// limit and the phone adds none.
    public var minimumInterval: TimeInterval? {
        switch self {
        // Services, listener files and the place summary.
        case .cheap: return 10 * 60
        // One read per 15 minutes, and four seats per request, on the Mac.
        case .seats: return 15 * 60
        // The bridge's own ten-minute floor, counted from the last attempt.
        case .fleetView: return 10 * 60
        // The helper forces a plan and rate-limits the server's own reads.
        case .server, .controls, .recall: return nil
        }
    }
}

/// The phone's own read budget.  It only ever delays a read the owner asked for; it
/// never sends one on its own.
public struct RefreshBudget: Equatable, Sendable {
    public struct Decision: Equatable, Sendable {
        public let isAllowed: Bool
        public let nextAllowedAt: Date?

        public init(isAllowed: Bool, nextAllowedAt: Date?) {
            self.isAllowed = isAllowed
            self.nextAllowedAt = nextAllowedAt
        }
    }

    private var lastAttempts: [RefreshKind: Date] = [:]

    public init() {}

    /// The first instant at which this kind may be asked for again, or nil when it
    /// may be asked for now.
    public func nextAllowed(_ kind: RefreshKind, at now: Date) -> Date? {
        guard let interval = kind.minimumInterval, let last = lastAttempts[kind] else { return nil }
        let next = last.addingTimeInterval(interval)
        return next > now ? next : nil
    }

    /// Asks for one read.  A refused ask is not an attempt, so it never moves the floor.
    @discardableResult
    public mutating func attempt(_ kind: RefreshKind, at now: Date) -> Decision {
        if let next = nextAllowed(kind, at: now) {
            return Decision(isAllowed: false, nextAllowedAt: next)
        }
        lastAttempts[kind] = now
        return Decision(
            isAllowed: true,
            nextAllowedAt: kind.minimumInterval.map { now.addingTimeInterval($0) }
        )
    }
}

public extension PhoneDestination {
    /// The read verb a pull-to-refresh on this panel asks for.  Panels with no verb of
    /// their own use the cheap read, which is the one the design gives to the Mac's
    /// services, listener files and place summary.
    var refreshKind: RefreshKind {
        switch self {
        case .overview, .services, .macAgents, .complianceGrid, .driftHistory, .seatDetail,
             .hosts, .appProcesses, .virtualMachines, .bearers, .actionHistory:
            return .cheap
        case .serverStatus, .operator, .serverResourceLimits, .serverUpdates:
            return .server
        case .appsAndWork:
            return .fleetView
        case .seats:
            return .seats
        case .controls:
            return .controls
        }
    }
}
