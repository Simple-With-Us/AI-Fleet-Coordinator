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

    public init(panel: PhoneDestination, rowID: String?) {
        self.panel = panel
        self.rowID = rowID
    }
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

/// The text every panel and every row of one snapshot answers a search with, built once.
///
/// The snapshot itself cannot keep an index, so a caller that searches repeatedly holds
/// one of these for as long as it holds the snapshot: a keystroke then scans text that
/// is already joined and lowercased instead of rebuilding every row's text, and a row
/// lookup resolves through the same index instead of scanning the panel again.
///
/// The text is exactly the text `CompanionSnapshot.search(_:)` joined row by row, so
/// the matches and their order are the same.  It is deliberately not `PanelIndex`'s
/// haystack: that one carries evidence labels and no panel name, so it answers a
/// different question.
public struct SnapshotSearchIndex: Sendable {
    private struct Panel: Sendable {
        let destination: PhoneDestination
        let name: String
        let keywords: String
        let rows: [ReadingRow]
        let haystacks: [String]
        let titles: [String]
        let positions: [String: Int]
    }

    private let panels: [Panel]

    public init(_ snapshot: CompanionSnapshot) {
        panels = PhoneDestination.allCases.map { destination in
            let name = destination.title.lowercased()
            let keywords = [name, destination.tab.title.lowercased(), destination.searchTerms]
                .joined(separator: " ")
            let rows = snapshot.rows(for: destination)
            var haystacks = [String](), titles = [String]()
            var positions = [String: Int](minimumCapacity: rows.count)
            haystacks.reserveCapacity(rows.count)
            titles.reserveCapacity(rows.count)
            for (offset, row) in rows.enumerated() {
                // The first row wins, so a duplicated id never changes what a key resolves to.
                if positions[row.id] == nil { positions[row.id] = offset }
                haystacks.append(Self.haystack(for: row, panelName: name))
                titles.append(row.title.lowercased())
            }
            return Panel(
                destination: destination, name: name, keywords: keywords, rows: rows,
                haystacks: haystacks, titles: titles, positions: positions
            )
        }
    }

    /// The same answer the snapshot gives row by row, from text this index already holds.
    /// Every term must match.  A verb finds its subject and never invokes an offer.
    public func search(_ query: String) -> [QuickMatch] {
        let terms = query.lowercased().split(whereSeparator: \.isWhitespace).map(String.init)
        let phrase = terms.joined(separator: " ")
        var exact = [QuickMatch](), objects = [QuickMatch](), panelMatches = [QuickMatch]()
        for panel in panels {
            if terms.allSatisfy({ panel.keywords.contains($0) }) {
                let match = QuickMatch(panel: panel.destination, rowID: nil)
                if panel.name == phrase { exact.append(match) }
                else { panelMatches.append(match) }
            }
            guard !terms.isEmpty else { continue }
            for offset in panel.haystacks.indices
            where terms.allSatisfy({ panel.haystacks[offset].contains($0) }) {
                let match = QuickMatch(panel: panel.destination, rowID: panel.rows[offset].id)
                if panel.titles[offset] == phrase { exact.append(match) }
                else { objects.append(match) }
            }
        }
        return exact + objects + panelMatches
    }

    /// One row by its stable key, without scanning the panel.
    public func row(for key: ReadingKey) -> ReadingRow? {
        guard let panel = panels.first(where: { $0.destination == key.panel }) else { return nil }
        return panel.positions[key.rowID].map { panel.rows[$0] }
    }

    private static func haystack(for row: ReadingRow, panelName: String) -> String {
        ([row.title, row.source, row.detail, panelName] + row.controls.map(\.title)
            + row.evidence.map(\.value)).joined(separator: " ").lowercased()
    }
}

public extension CompanionSnapshot {
    func reading(_ key: ReadingKey) -> ReadingRow? {
        rows(for: key.panel).first { $0.id == key.rowID }
    }

    /// A caller that searches more than once against the same snapshot keeps a
    /// `SnapshotSearchIndex` instead, so the text is built once rather than per query.
    func search(_ query: String) -> [QuickMatch] {
        SnapshotSearchIndex(self).search(query)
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
