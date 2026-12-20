import Foundation

public enum Connection: String, Equatable, Sendable {
    case disconnected
    case fixture
    case reported
}

public struct ReadingRow: Identifiable, Equatable, Sendable {
    public let id: String
    public var title: String
    public var detail: String
    public var state: ReadingState
    public var source: String
    public var controls: [ControlOffer]
    public var observation: ObservationStamp?
    public var recovery: ReportRecovery?
    public var evidence: [EvidenceField] = []
    public var related: [ReadingKey] = []
    public var seatID: String?
    public var ruleID: String?

    public init(
        id: String, title: String, detail: String, state: ReadingState, source: String,
        controls: [ControlOffer] = []
    ) {
        self.id = id
        self.title = title
        self.detail = detail
        self.state = state
        self.source = source
        self.controls = controls
    }
}

/// One non-healthy reading in the Overview queue, with the panel it came
/// from so the owner can tell where it belongs without opening it.
public struct AttentionItem: Identifiable, Equatable, Sendable {
    public let destination: PhoneDestination
    public let row: ReadingRow

    public init(destination: PhoneDestination, row: ReadingRow) {
        self.destination = destination
        self.row = row
    }

    public var id: String { destination.rawValue + "/" + row.id }
}

public struct AuditRow: Identifiable, Equatable, Sendable {
    public let id: String
    public var title: String
    public var detail: String
    public var state: ReadingState
    public var when: String

    public init(id: String, title: String, detail: String, state: ReadingState, when: String) {
        self.id = id
        self.title = title
        self.detail = detail
        self.state = state
        self.when = when
    }
}

public struct PlaceCard: Equatable, Sendable {
    public var state: ReadingState
    public var line: String
    public var source: String

    public init(state: ReadingState, line: String, source: String) {
        self.state = state
        self.line = line
        self.source = source
    }
}

/// Everything the phone can show.  A disconnected snapshot has no rows and no history.
public struct CompanionSnapshot: Equatable, Sendable {
    public var connection: Connection
    public var banner: String
    public var mac: PlaceCard
    public var server: PlaceCard
    public internal(set) var serverWidgetSummary: FleetWidgetSummary?
    public var verdict: String
    public var refreshedNote: String
    public var operatorPaused: Bool
    public var inFlightTitle: String?
    public var services: [ReadingRow]
    public var agents: [ReadingRow]
    public var grid: [ReadingRow]
    public var drift: [ReadingRow]
    public var seatSetup: [ReadingRow]
    public var units: [ReadingRow]
    public var operatorRows: [ReadingRow]
    public var resources: [ReadingRow]
    public var updates: [ReadingRow]
    public var apps: [ReadingRow]
    public var seats: [ReadingRow]
    public var knobs: [ReadingRow]
    public var tools: [ReadingRow]
    public var processes: [ReadingRow]
    public var machines: [ReadingRow]
    public var bearers: [ReadingRow]
    public var history: [AuditRow]
    public var about: [ReadingRow]
    public var seatEvidence: [SeatEvidenceSeat] = []

    /// Inventory supports item comparisons without a Mac compliance verdict.
    public var showsInventoryOnly: Bool {
        connection == .reported && !seatEvidence.isEmpty
            && seatEvidence.allSatisfy { $0.checks.allSatisfy { $0.kind == .inventory } }
    }

    public init(
        connection: Connection, banner: String, mac: PlaceCard, server: PlaceCard, verdict: String,
        refreshedNote: String, operatorPaused: Bool, inFlightTitle: String?,
        services: [ReadingRow], agents: [ReadingRow], grid: [ReadingRow], drift: [ReadingRow],
        seatSetup: [ReadingRow], units: [ReadingRow], operatorRows: [ReadingRow],
        resources: [ReadingRow], updates: [ReadingRow], apps: [ReadingRow], seats: [ReadingRow],
        knobs: [ReadingRow], tools: [ReadingRow], processes: [ReadingRow], machines: [ReadingRow],
        bearers: [ReadingRow], history: [AuditRow], about: [ReadingRow]
    ) {
        self.connection = connection
        self.banner = banner
        self.mac = mac
        self.server = server
        self.verdict = verdict
        self.refreshedNote = refreshedNote
        self.operatorPaused = operatorPaused
        self.inFlightTitle = inFlightTitle
        self.services = services
        self.agents = agents
        self.grid = grid
        self.drift = drift
        self.seatSetup = seatSetup
        self.units = units
        self.operatorRows = operatorRows
        self.resources = resources
        self.updates = updates
        self.apps = apps
        self.seats = seats
        self.knobs = knobs
        self.tools = tools
        self.processes = processes
        self.machines = machines
        self.bearers = bearers
        self.history = history
        self.about = about
    }

    public static let disconnected = CompanionSnapshot(
        connection: .disconnected,
        banner: "No fleet connection.\u{00A0} The live bridge is not enabled.",
        mac: PlaceCard(state: .unavailable, line: "Not connected", source: "No paired host"),
        server: PlaceCard(state: .unavailable, line: "Not connected", source: "No paired host"),
        verdict: "Not known",
        refreshedNote: "No report",
        operatorPaused: false,
        inFlightTitle: nil,
        services: [], agents: [], grid: [], drift: [], seatSetup: [], units: [], operatorRows: [],
        resources: [], updates: [], apps: [], seats: [], knobs: [], tools: [], processes: [],
        machines: [], bearers: [], history: [], about: []
    )

    public func rows(for destination: PhoneDestination) -> [ReadingRow] {
        switch destination {
        case .overview: return []
        case .services: return services
        case .macAgents: return agents
        case .complianceGrid: return grid
        case .driftHistory: return drift
        case .seatDetail: return seatSetup
        case .serverStatus: return units
        case .operator: return operatorRows
        case .serverResourceLimits: return resources
        case .serverUpdates: return updates
        case .appsAndWork: return apps
        case .seats: return seats
        case .controls: return knobs
        case .hosts: return tools
        case .appProcesses: return processes
        case .virtualMachines: return machines
        case .bearers: return bearers
        case .actionHistory: return []
        }
    }

    /// The worst reading in one panel, or nil when the panel has no rows.
    /// Precise, unlike the place cards: an unavailable-only panel stays
    /// unavailable here instead of being folded into attention.
    public func worstState(for destination: PhoneDestination) -> ReadingState? {
        rows(for: destination).map(\.state).max { $0.severityRank < $1.severityRank }
    }

    /// Every non-healthy reading across the panels, worst first, for the
    /// Overview queue.  Within one severity the Mac sidebar's panel order
    /// and then the panel's own row order decide, so the queue is stable
    /// between refreshes that change nothing.
    public var attentionItems: [AttentionItem] {
        PhoneDestination.allCases
            .flatMap { destination in
                rows(for: destination)
                    .filter { $0.state != .healthy }
                    .map { AttentionItem(destination: destination, row: $0) }
            }
            .enumerated()
            .sorted { left, right in
                if left.element.row.state.severityRank != right.element.row.state.severityRank {
                    return left.element.row.state.severityRank > right.element.row.state.severityRank
                }
                return left.offset < right.offset
            }
            .map(\.element)
    }

    public var allOffers: [ControlOffer] {
        let rows = services + agents + grid + drift + seatSetup + units + operatorRows + resources
            + updates + apps + seats + knobs + tools + processes + machines + bearers + about
        return overviewOffers + rows.flatMap(\.controls)
    }

    public var overviewOffers: [ControlOffer] {
        guard connection == .fixture else { return [] }
        return [
            ControlPolicy.offer(
                id: "refresh-cheap", title: "Check The Mac Now", place: "On The Mac",
                risk: "Reads the fixture again.\u{00A0} Does not contact the Mac."
            ),
            ControlPolicy.offer(
                id: "refresh-server", title: "Check The Server Now", place: "On The Server",
                risk: "Reads the fixture again.\u{00A0} Does not probe the server."
            ),
        ]
    }

    public var panelCount: Int {
        PhoneDestination.allCases.filter { !$0.rowsEmpty(in: self) || $0 == .overview || $0 == .actionHistory }.count
    }

    mutating func touch(id: String, state: ReadingState, detail: String) {
        func update(_ rows: inout [ReadingRow]) {
            guard let index = rows.firstIndex(where: { $0.id == id }) else { return }
            rows[index].state = state
            rows[index].detail = detail
        }
        update(&services)
        update(&agents)
        update(&units)
        update(&resources)
        update(&updates)
    }

    public mutating func reconcileCards() {
        if let state = worst(services + agents) {
            mac.state = state
            mac.line = state == .healthy ? "OK" : "Needs a look"
        }
        if let state = worst(units + resources + updates) {
            server.state = state
            server.line = state == .healthy ? "OK" : "Needs a look"
        }
        // The verdict word follows the cards it is computed from, so a place that turns
        // healthy can never leave "Needs Attention" standing.  A snapshot that never held
        // the reports a verdict needs keeps saying so.
        if verdict != Self.noFleetVerdict {
            verdict = Self.verdict(mac: mac, server: server)
        }
    }

    /// The verdict a snapshot holds when the reports it needs are not both present.
    public static let noFleetVerdict = "No Fleet Verdict"

    /// The fleet verdict for two place cards.  The report projection applies the same rule
    /// after its report-presence check, and every reconciliation reuses it here.
    public static func verdict(mac: PlaceCard, server: PlaceCard) -> String {
        if mac.state == .attention || server.state == .attention {
            return "Needs Attention"
        }
        if mac.state == .unavailable || server.state == .unavailable {
            return "Incomplete Reports"
        }
        return "Both Places Current"
    }

    private func worst(_ rows: [ReadingRow]) -> ReadingState? {
        guard !rows.isEmpty else { return nil }
        if rows.contains(where: { $0.state != .healthy }) { return .attention }
        return .healthy
    }
}

extension PhoneDestination {
    func rowsEmpty(in snapshot: CompanionSnapshot) -> Bool {
        if self == .actionHistory { return snapshot.history.isEmpty }
        if self == .overview { return false }
        return snapshot.rows(for: self).isEmpty
    }
}
