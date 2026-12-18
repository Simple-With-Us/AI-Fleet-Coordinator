import Foundation

/// The phone's panels, in the Mac sidebar's order.
///
/// Raw values match `MusterDestination` in the Mac app.  An iOS-only screen is not
/// in this list, so a new Mac panel fails the parity test until the phone names it.
public enum PhoneDestination: String, CaseIterable, Identifiable, Codable, Sendable {
    case overview
    case services
    case macAgents
    case complianceGrid
    case driftHistory
    case seatDetail
    case serverStatus
    case `operator`
    case serverResourceLimits
    case serverUpdates
    case appsAndWork
    case seats
    case controls
    case hosts
    case appProcesses
    case virtualMachines
    case bearers
    case actionHistory

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .overview: return "Overview"
        case .services: return "Services"
        case .macAgents: return "Background Agents"
        case .complianceGrid: return "Compliance Grid"
        case .driftHistory: return "Drift History"
        case .seatDetail: return "Seat Setup"
        case .serverStatus: return "Server Status"
        case .operator: return "Operator"
        case .serverResourceLimits: return "Resource Limits"
        case .serverUpdates: return "Server Updates"
        case .appsAndWork: return "Apps & Work"
        case .seats: return "Seats"
        case .controls: return "Controls"
        case .hosts: return "Tools And Worker Health"
        case .appProcesses: return "App Processes"
        case .virtualMachines: return "Virtual Machines"
        case .bearers: return "Bearers"
        case .actionHistory: return "Action History"
        }
    }

    public var systemImage: String {
        switch self {
        case .overview: return "house"
        case .services: return "square.stack.3d.up"
        case .macAgents: return "gearshape.2"
        case .complianceGrid: return "square.grid.3x3"
        case .driftHistory: return "exclamationmark.triangle"
        case .seatDetail: return "checklist"
        case .serverStatus: return "cpu"
        case .operator: return "antenna.radiowaves.left.and.right"
        case .serverResourceLimits: return "dial.low"
        case .serverUpdates: return "arrow.down.circle"
        case .appsAndWork: return "list.bullet.rectangle"
        case .seats: return "person.2.badge.gearshape"
        case .controls: return "slider.horizontal.3"
        case .hosts: return "rectangle.split.2x1"
        case .appProcesses: return "rectangle.stack"
        case .virtualMachines: return "cube"
        case .bearers: return "key.horizontal"
        case .actionHistory: return "list.bullet.clipboard"
        }
    }

    public var tab: PhoneTab {
        switch self {
        case .overview:
            return .overview
        case .services, .macAgents, .complianceGrid, .driftHistory, .seatDetail:
            return .mac
        case .serverStatus, .operator, .serverResourceLimits, .serverUpdates:
            return .server
        case .appsAndWork, .seats, .controls, .hosts, .appProcesses, .virtualMachines, .bearers:
            return .fleet
        case .actionHistory:
            return .actions
        }
    }

    /// The line under the title.  Server and Operator readings say who reported them.
    public var sourceLine: String {
        switch self {
        case .serverStatus, .serverResourceLimits, .serverUpdates:
            return "Reported by the server"
        case .operator:
            return "Reported by the Operator"
        case .services, .macAgents, .complianceGrid, .driftHistory:
            return "On the Mac"
        case .overview, .seatDetail, .appsAndWork, .seats, .controls, .hosts, .appProcesses,
             .virtualMachines, .bearers, .actionHistory:
            return "Sources shown per reading"
        }
    }

    public static func listed(in tab: PhoneTab) -> [PhoneDestination] {
        allCases.filter { $0.tab == tab && $0 != .overview && $0 != .actionHistory }
    }
}

public enum PhoneTab: String, CaseIterable, Identifiable, Sendable {
    case overview
    case mac
    case server
    case fleet
    case actions

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .overview: return "Overview"
        case .mac: return "The Mac"
        case .server: return "The Server"
        case .fleet: return "Across The Fleet"
        case .actions: return "Actions"
        }
    }

    public var systemImage: String {
        switch self {
        case .overview: return "house"
        case .mac: return "desktopcomputer"
        case .server: return "server.rack"
        case .fleet: return "globe"
        case .actions: return "checkmark.shield"
        }
    }
}

public enum ReadingState: String, Equatable, Sendable {
    case healthy
    case attention
    case unavailable

    public var title: String {
        switch self {
        case .healthy: return "OK"
        case .attention: return "Needs Attention"
        case .unavailable: return "Unavailable"
        }
    }

    public var systemImage: String {
        switch self {
        case .healthy: return "checkmark.circle"
        case .attention: return "exclamationmark.circle"
        case .unavailable: return "minus.circle"
        }
    }

    /// How loudly a reading asks for the owner's eye: a panel that needs
    /// attention outranks one that is merely unavailable, and both outrank a
    /// healthy panel.  Overview ordering and panel badges share this scale so
    /// the two surfaces can never disagree about which panel comes first.
    public var severityRank: Int {
        switch self {
        case .healthy: return 0
        case .unavailable: return 1
        case .attention: return 2
        }
    }
}
