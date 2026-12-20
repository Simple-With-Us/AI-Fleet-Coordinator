import Foundation

/// A route resolves against the current snapshot each time it is displayed.
/// A renamed or removed reading must never retarget an outstanding review.
public struct ReadingKey: Hashable, Codable, Identifiable, Sendable {
    public let panel: PhoneDestination
    public let rowID: String
    public var id: String { panel.rawValue + "/" + rowID }

    public init(_ panel: PhoneDestination, _ rowID: String) {
        self.panel = panel
        self.rowID = rowID
    }
}

public struct EvidenceField: Equatable, Sendable {
    public let label: String
    public let value: String
    public init(_ label: String, _ value: String) {
        self.label = label
        self.value = value
    }
}

public struct ObservationStamp: Equatable, Sendable {
    public let collectedAt: Date
    public let validFor: TimeInterval
    public let generation: String

    public init(collectedAt: Date, validFor: TimeInterval, generation: String) {
        self.collectedAt = collectedAt
        self.validFor = validFor
        self.generation = generation
    }

    public func isCurrent(at date: Date) -> Bool {
        let age = date.timeIntervalSince(collectedAt)
        return !generation.isEmpty && validFor.isFinite && validFor > 0 && age >= 0 && age <= validFor
    }
}

/// A stopped producer must be established by a separate host probe.
/// Never infer the cause or which verb to offer from elapsed time alone.
public enum ReportRecovery: String, Sendable {
    case reporterStopped, copyStale, unreachable, waitingForReport

    public var explanation: String {
        switch self {
        case .reporterStopped: return "The server responded, but its reporting timer is stopped."
        case .copyStale: return "The server report is current.  Fetch the Mac’s copy again."
        case .unreachable: return "The server did not respond.  Reconnect to check its state."
        case .waitingForReport: return "Waiting for a new server report."
        }
    }
}

public extension ReadingRow {
    func displayState(at now: Date) -> ReadingState {
        if recovery == .reporterStopped { return .attention }
        if recovery != nil || observation?.isCurrent(at: now) == false { return .unavailable }
        return state
    }

    func mayOffer(_ action: ControlOffer, at now: Date) -> Bool {
        guard controls.contains(action), action.canRun else { return false }
        switch recovery {
        case .reporterStopped:
            // The narrow repair is the stopped reporter's own restart and its logs, and a
            // control id names the row it sits on, so no other row's verb can pass here.
            return ["unit/\(id)/restart", "unit/\(id)/logs"].contains(action.id)
        case .copyStale:
            return action.id == "refresh-server-copy"
        case .waitingForReport, .unreachable:
            return false
        case nil:
            guard action.id != "unit/unit-status/restart" else { return false }
            return observation?.isCurrent(at: now) != false
        }
    }
}

public struct QuickMatch: Identifiable, Equatable, Sendable {
    public let panel: PhoneDestination
    public let rowID: String?
    public var id: String { panel.rawValue + (rowID.map { "/" + $0 } ?? "") }
}

public extension PhoneDestination {
    var searchTerms: String {
        switch self {
        case .overview: return "home summary attention recovered"
        case .services: return "pm2 launchagent restart stop start policy free port"
        case .macAgents: return "background launchd login jobs hog hunter"
        case .complianceGrid: return "check rule proof compare passed covered"
        case .driftHistory: return "change alert exception previous"
        case .seatDetail: return "installed files configuration inventory"
        case .serverStatus: return "report timer unit logs journal systemd restart deploy"
        case .operator: return "wake wakes paused router notes queue chat letters listener resume"
        case .serverResourceLimits: return "memory cpu usage resource policy"
        case .serverUpdates: return "upgrade versions update"
        case .appsAndWork: return "repository branch claim lane pr pull requests linear"
        case .seats: return "agents availability quota sessions compare"
        case .controls: return "knobs settings flags infisical default"
        case .hosts: return "versions doctor worker health"
        case .appProcesses: return "process pid executable scan"
        case .virtualMachines: return "vm desktop botfleet"
        case .bearers: return "credential expiry rotate revoke mint"
        case .actionHistory: return "activity receipts approvals audit history"
        }
    }
}

public extension CompanionSnapshot {
    func reading(_ key: ReadingKey) -> ReadingRow? {
        rows(for: key.panel).first { $0.id == key.rowID }
    }

    // Every term must match.  A verb finds its subject and never invokes an offer.
    func search(_ query: String) -> [QuickMatch] {
        let terms = query.lowercased().split(whereSeparator: \.isWhitespace).map(String.init)
        var exact = [QuickMatch](), objects = [QuickMatch](), panels = [QuickMatch]()
        for panel in PhoneDestination.allCases {
            let name = panel.title.lowercased()
            let group = panel.tab.title.lowercased()
            let keywords = [name, group, panel.searchTerms].joined(separator: " ")
            if terms.allSatisfy({ keywords.contains($0) }) {
                let match = QuickMatch(panel: panel, rowID: nil)
                if name == terms.joined(separator: " ") { exact.append(match) }
                else { panels.append(match) }
            }
            guard !terms.isEmpty else { continue }
            for row in rows(for: panel) {
                let explicit = ([row.title, row.source, row.detail, name] + row.controls.map(\.title)
                    + row.evidence.map(\.value)).joined(separator: " ").lowercased()
                guard terms.allSatisfy({ explicit.contains($0) }) else { continue }
                let match = QuickMatch(panel: panel, rowID: row.id)
                if row.title.lowercased() == terms.joined(separator: " ") { exact.append(match) }
                else { objects.append(match) }
            }
        }
        return exact + objects + panels
    }

    func incidents(at date: Date) -> [AttentionItem] {
        PhoneDestination.allCases.flatMap { panel in
            rows(for: panel).compactMap { row -> AttentionItem? in
                var visible = row
                visible.state = row.displayState(at: date)
                guard visible.state != .healthy else { return nil }
                return AttentionItem(destination: panel, row: visible)
            }
        }.sorted {
            if $0.row.state != $1.row.state {
                return $0.row.state.severityRank > $1.row.state.severityRank
            }
            // Lead with a confirmed failed reporter. Keep each unrelated problem visible.
            return $0.row.recovery == .reporterStopped && $1.row.recovery != .reporterStopped
        }
    }
}
