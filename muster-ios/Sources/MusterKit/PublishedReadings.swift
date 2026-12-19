import Foundation

/// Metadata from an envelope the caller has authenticated and opened.
public struct PublishedReadingMetadata: Equatable, Sendable {
    public let host: String
    public let source: String
    public let schema: Int
    public let collectedAt: Date
    public let publishedAt: Date

    public init(host: String, source: String, schema: Int, collectedAt: Date, publishedAt: Date) {
        self.host = host
        self.source = source
        self.schema = schema
        self.collectedAt = collectedAt
        self.publishedAt = publishedAt
    }

    /// Use the original timestamp strings from the authenticated envelope.
    /// Decoding them through a millisecond formatter can invalidate a matching report.
    public init(host: String, source: String, schema: Int, collectedAt: String, publishedAt: String) throws {
        guard let collected = parseTime(collectedAt), let published = parseTime(publishedAt) else {
            throw PublishedReadingError.invalidTimestamp
        }
        self.init(host: host, source: source, schema: schema, collectedAt: collected, publishedAt: published)
    }
}

public enum PublishedReadingError: Error, Equatable, Sendable {
    case unsupported
    case invalidTimestamp
    case malformedProjection
    case invalidField(String)
    case superseded
}

/// In-memory read model for opened schema-1 server publisher projections.
/// The caller owns envelope authentication, key custody and any durable replay tracking.
public struct PublishedReadings: Sendable {
    public static let maximumPayloadBytes = 1_048_576
    static let maximumCollectionItems = 1_024
    static let maximumNestedItems = 128
    static var serverStatusLifetime: TimeInterval { Source.status.freshnessWindow }

    private var readings: [SourceKey: Reading] = [:]

    public init() {}

    public mutating func ingest(_ metadata: PublishedReadingMetadata, payload: Data, now: Date) throws {
        guard !payload.isEmpty, payload.count <= Self.maximumPayloadBytes else {
            throw PublishedReadingError.invalidField("payload")
        }
        guard let host = Host(rawValue: metadata.host),
              metadata.schema == 1,
              let source = Source(rawValue: metadata.source),
              source.supports(host: host) else {
            throw PublishedReadingError.unsupported
        }
        guard metadata.collectedAt.timeIntervalSince1970.isFinite,
              metadata.publishedAt.timeIntervalSince1970.isFinite,
              metadata.publishedAt >= metadata.collectedAt,
              metadata.publishedAt <= now.addingTimeInterval(60) else {
            throw PublishedReadingError.invalidTimestamp
        }
        let context = Context(host: host, source: source, collected: metadata.collectedAt)
        let reading: Reading
        do {
            reading = try project(payload, context: context)
        } catch let error as PublishedReadingError {
            throw error
        } catch {
            throw PublishedReadingError.malformedProjection
        }
        let key = SourceKey(host: host, source: source, partition: reading.partition)
        if let prior = readings[key], metadata.collectedAt <= prior.context.collected {
            throw PublishedReadingError.superseded
        }
        readings[key] = reading
    }

    public func snapshot(at now: Date) -> CompanionSnapshot {
        guard !readings.isEmpty else { return .disconnected }
        let ordered = readings.values.sorted { left, right in
            if left.context.host != right.context.host {
                return left.context.host.rawValue < right.context.host.rawValue
            }
            if left.context.source == right.context.source { return left.partition < right.partition }
            return left.context.source.rawValue < right.context.source.rawValue
        }
        func rows(_ panel: PhoneDestination) -> [ReadingRow] {
            var seen = Set<String>()
            return ordered.flatMap { $0.panels[panel] ?? [] }.compactMap { row in
                guard seen.insert(row.id).inserted else { return nil }
                var displayed = row
                displayed.state = displayed.displayState(at: now)
                return displayed
            }
        }

        var snapshot = CompanionSnapshot.disconnected
        snapshot.connection = .reported
        snapshot.banner = "Read-Only Reports"
        snapshot.mac = macCard(at: now)
        snapshot.server = serverCard(at: now)
        if let status = readings[SourceKey(host: .server, source: .status, partition: "")] {
            let state: FleetWidgetSummary.Status
            switch snapshot.server.state {
            case .healthy: state = .reported
            case .attention: state = .attention
            case .unavailable: state = .incomplete
            }
            snapshot.serverWidgetSummary = FleetWidgetSummary(status: state, collectedAt: status.context.collected)
        }
        snapshot.verdict = fleetVerdict(mac: snapshot.mac, server: snapshot.server)
        snapshot.refreshedNote = "Report times are shown with each reading."
        snapshot.services = rows(.services)
        snapshot.agents = rows(.macAgents)
        snapshot.grid = rows(.complianceGrid)
        snapshot.drift = rows(.driftHistory)
        snapshot.units = rows(.serverStatus)
        snapshot.resources = rows(.serverResourceLimits)
        snapshot.tools = rows(.hosts)
        snapshot.seatSetup = rows(.seatDetail)
        snapshot.apps = rows(.appsAndWork)
        snapshot.operatorRows = rows(.operator)
        snapshot.seats = rows(.seats)
        snapshot.knobs = rows(.controls)
        snapshot.processes = rows(.appProcesses)
        snapshot.machines = rows(.virtualMachines)
        snapshot.bearers = rows(.bearers)

        let hasCompliance = ordered.contains(where: { $0.context.source == .complianceGrid })
        let hasInventory = ordered.contains(where: { $0.context.source == .inventory })
        if hasCompliance || hasInventory {
            let combinedChecks = Dictionary(
                grouping: ordered.flatMap(\.seatChecks),
                by: \.seatID
            )
            let seatIDs = Set(snapshot.seats.compactMap(\.seatID)).union(combinedChecks.keys)
            snapshot.seatEvidence = seatIDs.sorted().map { id in
                let checks = combinedChecks[id]?.map(\.check) ?? []
                let hostLabel = hasCompliance && hasInventory
                    ? "Mac & Server"
                    : (hasCompliance ? "Mac Compliance" : "Server Inventory")
                return SeatEvidenceSeat(id: id, name: id, host: hostLabel, checks: checks)
            }
        }

        if let listener = readings[SourceKey(host: .server, source: .operatorStatus, partition: "")],
           listener.context.stamp.isCurrent(at: now), let paused = listener.paused {
            snapshot.operatorPaused = paused
        }
        snapshot.history = ordered.flatMap(\.audit)
            .sorted { $0.time > $1.time }
            .map(\.row)
        return snapshot
    }
}

private extension PublishedReadings {
    enum Host: String, Hashable, Sendable {
        case mac
        case server
    }

    enum Source: String, Hashable, Sendable {
        // Server sources
        case status = "server-status"
        case operationsAudit = "server-ops-audit-tail"
        case resourceAudit = "resource-policy-audit-tail"
        case resources = "resource-status"
        case inventory = "server-seat-inventory"
        case operatorStatus = "eavesdropper-status"
        case allowlist = "ops-allowlist"
        // Shared host sources (distinct SourceKey.host and row ID prefix per host)
        case doctor = "doctor-report"
        case lanes = "fleet-view-lanes"
        // Mac sources
        case placeSummary = "place-summary"
        case fleetServices = "fleet-services"
        case macAgents = "mac-agents"
        case complianceGrid = "compliance-grid"
        case driftHistory = "drift-history"
        case seatActivity = "seat-activity"
        case controls = "controls"
        case bearers = "bearers"
        case virtualMachines = "virtual-machines"
        case appProcesses = "app-processes"
        case workerHealth = "worker-health"
        case macOpsAudit = "ops-audit-tail"
        case knobsAudit = "knobs-audit-tail"

        func supports(host: Host) -> Bool {
            switch self {
            case .status, .operationsAudit, .resourceAudit, .resources, .inventory, .operatorStatus, .allowlist:
                return host == .server
            case .doctor, .lanes:
                return true
            case .placeSummary, .fleetServices, .macAgents, .complianceGrid, .driftHistory,
                 .seatActivity, .controls, .bearers, .virtualMachines, .appProcesses,
                 .workerHealth, .macOpsAudit, .knobsAudit:
                return host == .mac
            }
        }

        var freshnessWindow: TimeInterval {
            switch self {
            case .operatorStatus: return 5 * 60
            case .placeSummary, .fleetServices, .macAgents, .seatActivity:
                return 15 * 60
            // Published inventory follows the six-hour spool cadence. The Mac's
            // five-minute cache governs its direct, on-demand inventory reads.
            case .inventory: return 6 * 3_600
            case .status, .doctor, .lanes, .resources, .operationsAudit, .resourceAudit, .allowlist,
                 .complianceGrid, .driftHistory, .controls, .bearers, .virtualMachines,
                 .appProcesses, .workerHealth, .macOpsAudit, .knobsAudit:
                return 45 * 60
            }
        }
    }

    struct SourceKey: Hashable, Sendable {
        let host: Host
        let source: Source
        let partition: String
    }

    struct Context: Sendable {
        let host: Host
        let source: Source
        let collected: Date

        var stamp: ObservationStamp {
            ObservationStamp(
                collectedAt: collected, validFor: source.freshnessWindow,
                generation: "\(host.rawValue):\(source.rawValue):\(collected.timeIntervalSince1970)"
            )
        }

        func checkTime(_ raw: String) throws {
            guard parseTime(raw) == collected else { throw PublishedReadingError.invalidTimestamp }
        }

        func row(
            _ id: String, _ title: String, _ detail: String, _ state: ReadingState,
            evidence: [EvidenceField] = []
        ) -> ReadingRow {
            let publisher: String
            if source == .operatorStatus {
                publisher = "Reported by the Operator"
            } else if host == .mac {
                publisher = "Reported by the Mac"
            } else {
                publisher = "Reported by the server"
            }
            var row = ReadingRow(id: id, title: title, detail: detail, state: state, source: publisher)
            row.observation = stamp
            row.evidence = evidence
            return row
        }
    }

    struct Reading: Sendable {
        let context: Context
        var partition = ""
        var panels: [PhoneDestination: [ReadingRow]] = [:]
        var seatChecks: [SeatCheckRecord] = []
        var audit: [TimedAudit] = []
        var paused: Bool?
        var macPlaceState: ReadingState?
        var macSummaryLine: String?
    }

    struct SeatCheckRecord: Sendable {
        let seatID: String
        let check: SeatEvidenceCheck
    }

    struct TimedAudit: Sendable {
        let time: Date
        let row: AuditRow
    }

    func fleetVerdict(mac: PlaceCard, server: PlaceCard) -> String {
        guard readings[SourceKey(host: .mac, source: .placeSummary, partition: "")] != nil,
              readings[SourceKey(host: .server, source: .status, partition: "")] != nil else {
            return "No Fleet Verdict"
        }
        if mac.state == .attention || server.state == .attention {
            return "Needs Attention"
        }
        if mac.state == .unavailable || server.state == .unavailable {
            return "Incomplete Reports"
        }
        return "Both Places Current"
    }

    func macCard(at now: Date) -> PlaceCard {
        guard let report = readings[SourceKey(host: .mac, source: .placeSummary, partition: "")] else {
            return PlaceCard(state: .unavailable, line: "No Mac Report", source: "No reading")
        }
        let source = "Reported by the Mac"
        guard report.context.stamp.isCurrent(at: now) else {
            let line = report.context.collected > now ? "Future-Dated Report" : "Mac Report Out Of Date"
            return PlaceCard(state: .unavailable, line: line, source: source)
        }
        let state = report.macPlaceState ?? .unavailable
        let fallbackLine: String
        switch state {
        case .healthy: fallbackLine = "Report Current"
        case .attention: fallbackLine = "Reported Exceptions"
        case .unavailable: fallbackLine = "Report Incomplete"
        }
        return PlaceCard(state: state, line: report.macSummaryLine ?? fallbackLine, source: source)
    }

    func serverCard(at now: Date) -> PlaceCard {
        let source = "Reported by the server"
        guard let report = readings[SourceKey(host: .server, source: .status, partition: "")] else {
            return PlaceCard(state: .unavailable, line: "No Server Report", source: source)
        }
        guard report.context.stamp.isCurrent(at: now) else {
            let line = report.context.collected > now ? "Future-Dated Report" : "Server Report Out Of Date"
            return PlaceCard(state: .unavailable, line: line, source: source)
        }
        let observations = report.panels[.serverStatus] ?? []
        if observations.contains(where: { $0.state == .attention }) {
            return PlaceCard(state: .attention, line: "Reported Exceptions", source: source)
        }
        if observations.isEmpty || observations.contains(where: { $0.state == .unavailable }) {
            return PlaceCard(state: .unavailable, line: "Report Incomplete", source: source)
        }
        return PlaceCard(state: .healthy, line: "Report Current", source: source)
    }

    func project(_ data: Data, context: Context) throws -> Reading {
        let decoder = JSONDecoder()
        switch context.source {
        case .status:
            return try decoder.decode(ServerStatus.self, from: data).reading(context)
        case .operationsAudit, .resourceAudit, .macOpsAudit, .knobsAudit:
            let report = try decoder.decode(AuditTail.self, from: data)
            return Reading(context: context, audit: report.rows.enumerated().compactMap { index, row in
                row.project(context, index: index)
            })
        case .resources:
            let report = try decoder.decode(Resources.self, from: data)
            guard report.contract == "muster-resource-status/1" else { throw PublishedReadingError.unsupported }
            try context.checkTime(report.generatedAt)
            return Reading(context: context, panels: [.serverResourceLimits: report.fields.compactMap { $0.row(context) }])
        case .doctor:
            let report = try decoder.decode(Doctor.self, from: data)
            try context.checkTime(report.generatedAt)
            return Reading(context: context, panels: [.hosts: report.tools.compactMap { $0.row(context) }])
        case .inventory:
            return try decoder.decode(Inventory.self, from: data).reading(context)
        case .lanes:
            let report = try decoder.decode(Lanes.self, from: data)
            try context.checkTime(report.generatedAt)
            return Reading(context: context, panels: [.appsAndWork: report.lanes.compactMap { $0.row(context) }])
        case .operatorStatus:
            let report = try decoder.decode(Operator.self, from: data)
            return try report.reading(context)
        case .allowlist:
            let report = try decoder.decode(AllowlistVersion.self, from: data)
            guard report.schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            return Reading(context: context)
        case .placeSummary:
            return try decoder.decode(MacPlaceSummary.self, from: data).reading(context)
        case .fleetServices:
            return try decoder.decode(MacServicesPayload.self, from: data).reading(context)
        case .macAgents:
            return try decoder.decode(MacAgentsPayload.self, from: data).reading(context)
        case .complianceGrid:
            return try decoder.decode(MacComplianceGridPayload.self, from: data).reading(context)
        case .driftHistory:
            return try decoder.decode(MacDriftHistoryPayload.self, from: data).reading(context)
        case .seatActivity:
            return try decoder.decode(MacSeatActivityPayload.self, from: data).reading(context)
        case .controls:
            return try decoder.decode(MacControlsPayload.self, from: data).reading(context)
        case .bearers:
            return try decoder.decode(MacBearersPayload.self, from: data).reading(context)
        case .virtualMachines:
            return try decoder.decode(MacVirtualMachinesPayload.self, from: data).reading(context)
        case .appProcesses:
            return try decoder.decode(MacAppProcessesPayload.self, from: data).reading(context)
        case .workerHealth:
            return try decoder.decode(MacWorkerHealthPayload.self, from: data).reading(context)
        }
    }
}

private extension PublishedReadings {
    struct ServerStatus: Decodable {
        let schemaVersion: Int
        let tool: String
        let generatedAt: String
        let hostMetrics: Metrics?
        let services: [Unit]?
        let coolify: [Application]?
        let processes: [Process]?
        let files: [File]?

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1, tool == "fleet-server-status" else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            let units = services?.compactMap { $0.row(context) } ?? []
            let apps = coolify?.compactMap { $0.row(context) } ?? []
            let metrics = hostMetrics?.rows(context) ?? []
            let config = files?.enumerated().compactMap { $0.element.row(context, index: $0.offset) } ?? []
            return Reading(context: context, panels: [
                .serverStatus: units + apps + metrics + config,
                .appProcesses: processes?.enumerated().compactMap { $0.element.row(context, index: $0.offset) } ?? []
            ])
        }

        struct Metrics: Decodable {
            let loadAverage: NumericValue?
            let cpuCount: ReadingInteger?
            let rebootRequired: Bool?
            let uptimeSeconds: ReadingInteger?
            let memory: Capacity?
            let swap: Capacity?
            let disks: [Disk]?

            struct Capacity: Decodable {
                let totalBytes: ReadingInteger?
                let availableBytes: ReadingInteger?
                let freeBytes: ReadingInteger?
            }

            struct Disk: Decodable {
                let mount: String?
                let totalBytes: ReadingInteger?
                let usedBytes: ReadingInteger?
                let freeBytes: ReadingInteger?
            }

            func rows(_ context: Context) -> [ReadingRow] {
                var evidence: [EvidenceField] = []
                if let load = loadAverage?.text { evidence.append(EvidenceField("Load Average", load)) }
                if let cpuCount = cpuCount?.value, cpuCount > 0 {
                    evidence.append(EvidenceField("CPU Count", String(cpuCount)))
                }
                if let uptimeSeconds = uptimeSeconds?.value {
                    evidence.append(EvidenceField("Uptime", "\(uptimeSeconds) s"))
                }
                if let capacity = bytes(memory?.availableBytes), let total = bytes(memory?.totalBytes) {
                    evidence.append(EvidenceField("Memory Available", "\(capacity) Of \(total)"))
                }
                if let capacity = bytes(swap?.freeBytes), let total = bytes(swap?.totalBytes) {
                    evidence.append(EvidenceField("Swap Free", "\(capacity) Of \(total)"))
                }
                if let rebootRequired {
                    evidence.append(EvidenceField("Reboot Required", rebootRequired ? "Yes" : "No"))
                }
                var rows: [ReadingRow] = []
                if !evidence.isEmpty {
                    let reboot = rebootRequired == true
                    rows.append(context.row("server-host", "Host Metrics", reboot ? "Reboot Required" : "Reported Metrics",
                                            reboot ? .attention : .healthy, evidence: evidence))
                }
                rows += disks?.enumerated().compactMap { index, disk in
                    guard let name = label(disk.mount),
                          let total = bytes(disk.totalBytes), let free = bytes(disk.freeBytes) else { return nil }
                    var evidence = [EvidenceField("Total", total), EvidenceField("Free", free)]
                    if let used = bytes(disk.usedBytes) { evidence.append(EvidenceField("Used", used)) }
                    return context.row("server-disk-\(index)", name, "\(free) Free Of \(total)", .healthy,
                                       evidence: evidence)
                } ?? []
                return rows
            }
        }

        struct Unit: Decodable {
            let unit: String?
            let scope: String?
            let activeState: String?
            let subState: String?

            func row(_ context: Context) -> ReadingRow? {
                guard let unit = identifier(unit) else { return nil }
                let unitScope = ["system", "user"].contains(scope ?? "") ? scope ?? "Unknown" : "Unknown"
                let status = label(activeState) ?? "Unknown"
                let evidence = [EvidenceField("Scope", unitScope), EvidenceField("Active State", status)]
                    + (label(subState).map { [EvidenceField("Substate", $0)] } ?? [])
                let state = reportState(activeState, good: ["active"], bad: ["failed", "inactive"])
                return context.row("server-unit-\(unitScope)-\(unit)", unit, status, state, evidence: evidence)
            }
        }

        struct Application: Decodable {
            let uuid: String?
            let name: String?
            let state: String?
            let cpu: NumericValue?
            let memory: NumericValue?

            func row(_ context: Context) -> ReadingRow? {
                guard let name = label(name) else { return nil }
                var evidence: [EvidenceField] = []
                if let cpu = cpu?.text { evidence.append(EvidenceField("CPU", cpu)) }
                if let memory = memory?.text { evidence.append(EvidenceField("Memory", memory)) }
                let status = reportState(state, good: ["running", "running:healthy", "healthy"],
                                         bad: ["exited", "stopped", "unhealthy", "running:unhealthy"])
                return context.row("server-app-\(identifier(uuid) ?? name)", name, label(state) ?? "Unknown",
                                   status, evidence: evidence)
            }
        }

        struct Process: Decodable {
            let name: String?
            let cpuPercent: NumericValue?
            let memoryBytes: ReadingInteger?

            func row(_ context: Context, index: Int) -> ReadingRow? {
                guard let name = identifier(name) else { return nil }
                var evidence: [EvidenceField] = []
                if let cpu = cpuPercent?.text { evidence.append(EvidenceField("CPU", "\(cpu)%")) }
                if let memory = bytes(memoryBytes) { evidence.append(EvidenceField("Memory", memory)) }
                return context.row("server-busy-process-\(index)-\(name)", name,
                                   "Reported by the server process sampler", .healthy, evidence: evidence)
            }
        }

        struct File: Decodable {
            let path: String?
            let drift: String?

            func row(_ context: Context, index: Int) -> ReadingRow? {
                guard let drift = identifier(drift) else { return nil }
                let roots = ["~/", "$CHECKOUT/", "$LANES/", "$CODE/"]
                let path = path.flatMap { value in
                    roots.contains { value.hasPrefix($0) } ? value : nil
                }
                let pathTitle = path?.split(separator: "/").last.flatMap { identifier(String($0)) }
                return context.row("server-config-\(index)", pathTitle ?? "Configuration File", drift,
                                   reportState(drift, good: ["unchanged", "new", "info"], bad: ["changed", "missing"]))
            }
        }
    }

    struct Resources: Decodable {
        let contract: String
        let generatedAt: String
        let fields: [Field]

        struct Field: Decodable {
            let field: String?
            let limit: NumericValue?
            let value: NumericValue?
            let state: String?

            func row(_ context: Context) -> ReadingRow? {
                guard let field = identifier(field) else { return nil }
                var evidence: [EvidenceField] = []
                if let value = value?.text { evidence.append(EvidenceField("Observed", value)) }
                if let limit = limit?.text { evidence.append(EvidenceField("Limit", limit)) }
                return context.row("server-resource-\(field)", field, label(state) ?? "Unknown",
                                   reportState(state, good: ["ok", "within"], bad: ["exceeded", "failed"]),
                                   evidence: evidence)
            }
        }
    }

    struct Doctor: Decodable {
        let generatedAt: String
        let tools: [Tool]

        struct Tool: Decodable {
            let tool: String?
            let state: String?
            let version: String?
            let basis: String?

            func row(_ context: Context) -> ReadingRow? {
                guard let tool = identifier(tool) else { return nil }
                var evidence: [EvidenceField] = []
                if let version = label(version) { evidence.append(EvidenceField("Version", version)) }
                if let basis = label(basis) { evidence.append(EvidenceField("Basis", basis)) }
                return context.row("\(context.host.rawValue)-tool-\(tool)", tool, label(state) ?? "Unknown",
                                   reportState(state, good: ["ok", "installed"], bad: ["missing", "failed", "error"]),
                                   evidence: evidence)
            }
        }
    }

    struct Inventory: Decodable {
        let contract: String
        let generatedAt: String
        let platform: String
        let seats: [Seat]

        func reading(_ context: Context) throws -> Reading {
            let name = platform.utf8
            guard contract == "muster-seat-inventory/1", (1...32).contains(name.count),
                  let first = name.first, (97...122).contains(first),
                  name.dropFirst().allSatisfy({ (97...122).contains($0) || (48...57).contains($0) || $0 == 45 })
            else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)

            var rows: [ReadingRow] = []
            var records: [SeatCheckRecord] = []
            var seen: [String: [String: SeatEvidenceCheck]] = [:]
            var rowIDs = Set<String>()
            for seat in seats {
                guard let id = identifier(seat.seat) else { continue }
                let check = seat.check(context, platform: platform)
                if let check {
                    if let prior = seen[id]?[check.ruleID] {
                        guard prior == check else { throw PublishedReadingError.malformedProjection }
                        continue
                    }
                    seen[id, default: [:]][check.ruleID] = check
                    records.append(SeatCheckRecord(seatID: id, check: check))
                }
                var row = seat.row(context, seatID: id, platform: platform)
                row.ruleID = check?.ruleID
                if rowIDs.insert(row.id).inserted { rows.append(row) }
            }
            return Reading(context: context, partition: platform, panels: [.seatDetail: rows], seatChecks: records)
        }

        struct Seat: Decodable {
            let seat: String?
            let kind: String?
            let holder: String?
            let installed: Bool?
            let version: String?

            func row(_ context: Context, seatID: String, platform: String) -> ReadingRow {
                let item = identifier(kind)
                let holderID = identifier(holder)
                let holderKey = holderID ?? (holder == nil ? "" : "?")
                var evidence = [EvidenceField("Platform", platform), EvidenceField("Kind", item ?? "Unknown")]
                if let holderID { evidence.append(EvidenceField("Holder", holderID)) }
                if let version = label(version) { evidence.append(EvidenceField("Version", version)) }
                var row = context.row("server-inventory:\(platform):\(seatID):\(item ?? ""):\(holderKey)", seatID,
                                      availability(installed, yes: "Installed", no: "Missing"),
                                      readingState(installed), evidence: evidence)
                row.seatID = seatID
                return row
            }

            func check(_ context: Context, platform: String) -> SeatEvidenceCheck? {
                let holderID = identifier(holder)
                guard let item = identifier(kind), holder == nil || holderID != nil else { return nil }
                let observation = SeatInventoryObservation(
                    platform: platform, item: item, holder: holderID, installed: installed, version: label(version)
                )
                // The inventory reports installation only. No compliance proof is projected.
                return SeatEvidenceCheck(
                    ruleID: "inventory:\(platform):\(item):\(holderID ?? "")", title: item, kind: .inventory,
                    state: .unknown, source: "Server Seat Inventory", observedAt: context.collected,
                    validThrough: context.collected.addingTimeInterval(context.source.freshnessWindow),
                    inventory: observation
                )
            }
        }
    }

    struct Lanes: Decodable {
        let generatedAt: String
        let lanes: [Lane]

        struct Lane: Decodable {
            let app: String?
            let seat: String?
            let slug: String?
            let branch: String?
            let changed: ReadingInteger?

            func row(_ context: Context) -> ReadingRow? {
                guard let app = label(app), app == app.trimmingCharacters(in: .whitespaces),
                      app != ".", app != "..", let slug = identifier(slug) else { return nil }
                // Hex encodes the label without losing spaces or introducing an ID separator.
                let appKey = app.utf8.map { String(format: "%02x", $0) }.joined()
                var evidence: [EvidenceField] = []
                if let seat = identifier(seat) { evidence.append(EvidenceField("Seat", seat)) }
                if let branch {
                    let parts = branch.split(separator: "/", omittingEmptySubsequences: false)
                    if parts.count <= 6 && parts.allSatisfy({ identifier(String($0)) != nil }) {
                        evidence.append(EvidenceField("Branch", branch))
                    }
                }
                // Fleet View cannot count changed files when a checkout is unreadable.
                evidence.append(EvidenceField("Changed Files", changed.map { String($0.value) } ?? "Unknown"))
                return context.row("\(context.host.rawValue)-lane-\(appKey)-\(slug)", app, slug,
                                   changed == nil ? .unavailable : .healthy, evidence: evidence)
            }
        }
    }

    struct Operator: Decodable {
        let schema: Int
        let generatedAt: String
        let operatorVoice: Voice?
        let pause: Pause?
        let seats: [Seat]?

        enum CodingKeys: String, CodingKey {
            case schema, generatedAt = "generated_at", operatorVoice = "operator_voice", pause, seats
        }

        struct Voice: Decodable { let available: Bool? }
        struct Pause: Decodable { let paused: Bool? }

        struct Seat: Decodable {
            let seat: String?
            let connected: Bool?
            let wake: String?
            let paused: Bool?
            let wakes24h: ReadingInteger?
            let heldBack: ReadingInteger?
            let leases: [Lease]?

            enum CodingKeys: String, CodingKey {
                case seat, connected, wake, paused, wakes24h = "wakes_24h", heldBack = "held_back", leases
            }

            struct Lease: Decodable {
                let letter: String?
                let platform: String?
                let alive: Bool?
                let pending: ReadingInteger?
            }

            func row(_ context: Context) -> ReadingRow? {
                guard let seat = identifier(seat) else { return nil }
                var evidence: [EvidenceField] = []
                if let wake = identifier(wake) { evidence.append(EvidenceField("Wake Route", wake)) }
                if let paused { evidence.append(EvidenceField("Paused", paused ? "Yes" : "No")) }
                if let wakes24h { evidence.append(EvidenceField("Wakes In 24 Hours", String(wakes24h.value))) }
                if let heldBack { evidence.append(EvidenceField("Held Back", String(heldBack.value))) }
                for lease in leases ?? [] {
                    guard let letter = identifier(lease.letter), let platform = identifier(lease.platform) else {
                        continue
                    }
                    let state = availability(lease.alive, yes: "Live", no: "Dormant")
                    evidence.append(EvidenceField(letter, "\(platform) · \(state)"))
                }
                let detail = availability(connected, yes: "Connected", no: "Disconnected")
                let state: ReadingState = paused == true ? .attention : readingState(connected)
                var row = context.row("server-seat-\(seat)", seat, detail, state, evidence: evidence)
                row.seatID = seat
                return row
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schema == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            let voice = operatorVoice?.available
            let paused = pause?.paused
            let status = [
                context.row("server-operator-voice", "Operator Availability",
                            availability(voice, yes: "Available", no: "Unavailable"), readingState(voice)),
                context.row("server-operator-pause", "Wake Delivery",
                            availability(paused, yes: "Paused", no: "Enabled"), readingState(paused.map { !$0 }))
            ]
            return Reading(context: context, panels: [
                .operator: status, .seats: seats?.compactMap { $0.row(context) } ?? []
            ], paused: paused)
        }
    }

    struct AllowlistVersion: Decodable { let schemaVersion: Int }

    struct AuditTail: Decodable {
        let rows: [Entry]

        struct Entry: Decodable {
            let time: String?
            let verb: String?
            let target: String?
            let result: String?
            let via: String?
            let source: String?
            let field: String?
            let jobId: String?

            func project(_ context: Context, index: Int) -> TimedAudit? {
                guard let time, let date = parseTime(time), date <= context.collected,
                      let verb = label(verb) else { return nil }
                let state = reportState(result, good: ["done", "applied", "success", "ok"],
                                        bad: ["failed", "refused", "error"])
                let detail = [label(target), identifier(field), label(result), identifier(via ?? source)]
                    .compactMap { $0 }.joined(separator: " · ")
                let id = "\(context.host.rawValue)-\(context.source.rawValue)-\(time)-\(identifier(jobId) ?? String(index))"
                return TimedAudit(time: date, row: AuditRow(id: id, title: verb, detail: detail, state: state,
                                                           when: formatTime(date)))
            }
        }
    }

    // MARK: - Mac schema-1 projections (`host == "mac"`)

    struct MacPlaceSummary: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let state: String?
        let summary: String?
        let driftedAgents: ReadingInteger?
        let complianceDrift: ReadingInteger?

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            let derivedState: ReadingState
            if let state {
                derivedState = try strictReportState(
                    state, field: "state",
                    good: ["ok", "healthy"],
                    bad: ["attention", "degraded", "failed"],
                    unavailable: ["unavailable", "unknown"]
                )
            } else if (driftedAgents?.value ?? 0) > 0 || (complianceDrift?.value ?? 0) > 0 {
                derivedState = .attention
            } else {
                derivedState = .unavailable
            }
            let safeSummary: String?
            if let summary {
                guard let validSummary = label(summary) else {
                    throw PublishedReadingError.invalidField("summary")
                }
                safeSummary = validSummary
            } else {
                safeSummary = nil
            }
            var reading = Reading(context: context)
            reading.macPlaceState = derivedState
            reading.macSummaryLine = safeSummary
            return reading
        }
    }

    struct MacServicesPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let services: [Service]

        struct Service: Decodable {
            let id: String?
            let title: String?
            let state: String?
            let policy: String?
            let ownerStopped: Bool?
            let detail: String?

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let id = identifier(id) else {
                    throw PublishedReadingError.invalidField("services[\(index)].id")
                }
                guard let title = label(title) else {
                    throw PublishedReadingError.invalidField("services[\(index)].title")
                }
                var evidence = [EvidenceField]()
                if let policy {
                    guard let safePolicy = label(policy) else {
                        throw PublishedReadingError.invalidField("services[\(index)].policy")
                    }
                    evidence.append(EvidenceField("Policy", safePolicy))
                }
                if let ownerStopped { evidence.append(EvidenceField("Owner Stop", ownerStopped ? "Yes" : "No")) }
                let safeDetail: String?
                if let detail {
                    guard let validDetail = label(detail) else {
                        throw PublishedReadingError.invalidField("services[\(index)].detail")
                    }
                    safeDetail = validDetail
                    evidence.append(EvidenceField("Status", validDetail))
                } else {
                    safeDetail = nil
                }
                let parsedState: ReadingState
                if let state {
                    parsedState = try strictReportState(
                        state, field: "services[\(index)].state",
                        good: ["running", "online", "ok", "healthy"],
                        bad: ["stopped", "errored", "failed", "degraded"],
                        unavailable: ["unknown", "unavailable", "absent"]
                    )
                } else {
                    parsedState = .unavailable
                }
                let rowState: ReadingState = (ownerStopped == true) ? .healthy : parsedState
                return context.row("mac-service-\(id)", title, safeDetail ?? label(state) ?? "Unknown",
                                   rowState, evidence: evidence)
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(services.count, field: "services")
            let rows = try services.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.services: rows])
        }
    }

    struct MacAgentsPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let agents: [Agent]

        struct Agent: Decodable {
            let agentLabel: String?
            let state: String?
            let installed: Bool?
            let drifted: Bool?
            let lastExitCode: Int?

            enum CodingKeys: String, CodingKey {
                case agentLabel = "label", state, installed, drifted, lastExitCode
            }

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let id = identifier(agentLabel) else {
                    throw PublishedReadingError.invalidField("agents[\(index)].label")
                }
                var evidence = [EvidenceField]()
                if let installed { evidence.append(EvidenceField("Installed", installed ? "Yes" : "No")) }
                if let drifted { evidence.append(EvidenceField("Drifted", drifted ? "Yes" : "No")) }
                if let lastExitCode { evidence.append(EvidenceField("Last Exit", String(lastExitCode))) }
                let parsedState: ReadingState
                if let state {
                    parsedState = try strictReportState(
                        state, field: "agents[\(index)].state",
                        good: ["running", "idle", "ok", "loaded"],
                        bad: ["failed", "crashed", "drifted"],
                        unavailable: ["unknown", "unavailable", "stopped", "unloaded"]
                    )
                } else {
                    parsedState = .unavailable
                }
                let rowState: ReadingState
                if drifted == true {
                    rowState = .attention
                } else if installed == false {
                    rowState = .unavailable
                } else {
                    rowState = parsedState
                }
                return context.row("mac-agent-\(id)", id,
                                   label(state) ?? availability(installed, yes: "Installed", no: "Absent"),
                                   rowState, evidence: evidence)
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(agents.count, field: "agents")
            let rows = try agents.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.macAgents: rows])
        }
    }

    struct MacComplianceGridPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let cells: [Cell]

        struct Cell: Decodable {
            let seat: String?
            let ruleId: String?
            let kind: String?
            let state: String?
            let required: String?
            let achieved: String?
            let rootedFile: String?
            let explanation: String?

            func project(_ context: Context, index: Int) throws -> (ReadingRow, SeatCheckRecord) {
                guard let seatID = identifier(seat) else {
                    throw PublishedReadingError.invalidField("cells[\(index)].seat")
                }
                guard let ruleID = identifier(ruleId) else {
                    throw PublishedReadingError.invalidField("cells[\(index)].ruleId")
                }
                guard let kindRaw = kind,
                      let evidenceKind = SeatEvidenceKind(rawValue: kindRaw),
                      evidenceKind != .inventory else {
                    throw PublishedReadingError.invalidField("cells[\(index)].kind")
                }
                guard let stateRaw = state,
                      let evidenceState = SeatEvidenceState(rawValue: stateRaw) else {
                    throw PublishedReadingError.invalidField("cells[\(index)].state")
                }
                let requiredLevel: SeatEvidenceLevel?
                if let required {
                    guard let level = SeatEvidenceLevel(rawValue: required) else {
                        throw PublishedReadingError.invalidField("cells[\(index)].required")
                    }
                    requiredLevel = level
                } else {
                    requiredLevel = nil
                }
                let achievedLevel: SeatEvidenceLevel?
                if let achieved {
                    guard let level = SeatEvidenceLevel(rawValue: achieved) else {
                        throw PublishedReadingError.invalidField("cells[\(index)].achieved")
                    }
                    achievedLevel = level
                } else {
                    achievedLevel = nil
                }
                let roots = ["~/", "$CHECKOUT/", "$LANES/", "$CODE/"]
                let safeFile = rootedFile.flatMap { value in
                    roots.contains(where: { value.hasPrefix($0) }) ? value.split(separator: "/").last.flatMap { identifier(String($0)) } : nil
                }
                let safeExplanation: String?
                if let explanation {
                    guard let valid = label(explanation) else {
                        throw PublishedReadingError.invalidField("cells[\(index)].explanation")
                    }
                    safeExplanation = valid
                } else {
                    safeExplanation = nil
                }
                var evidence = [
                    EvidenceField("Seat", seatID),
                    EvidenceField("Category", evidenceKind.title),
                    EvidenceField("State", evidenceState.title),
                ]
                if let requiredLevel { evidence.append(EvidenceField("Required", requiredLevel.rawValue)) }
                if let achievedLevel { evidence.append(EvidenceField("Achieved", achievedLevel.rawValue)) }
                if let safeFile { evidence.append(EvidenceField("File", safeFile)) }

                let rowState: ReadingState
                switch evidenceState {
                case .passed, .covered: rowState = .healthy
                case .drift, .missing: rowState = .attention
                case .unproven, .unsupported, .unknown: rowState = .unavailable
                }
                var row = context.row("mac-grid-\(seatID)-\(evidenceKind.rawValue)-\(ruleID)",
                                      "\(seatID) · \(evidenceKind.title)",
                                      safeExplanation ?? evidenceState.title,
                                      rowState, evidence: evidence)
                row.seatID = seatID
                row.ruleID = ruleID

                let check = SeatEvidenceCheck(
                    ruleID: ruleID,
                    title: safeFile ?? ruleID,
                    kind: evidenceKind,
                    state: evidenceState,
                    source: "Mac Compliance Engine",
                    observedAt: context.collected,
                    validThrough: context.collected.addingTimeInterval(context.source.freshnessWindow),
                    required: requiredLevel,
                    achieved: achievedLevel,
                    explanation: safeExplanation
                )
                return (row, SeatCheckRecord(seatID: seatID, check: check))
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(cells.count, field: "cells")
            var rows = [ReadingRow]()
            var checks = [SeatCheckRecord]()
            for (index, cell) in cells.enumerated() {
                let (row, check) = try cell.project(context, index: index)
                rows.append(row)
                checks.append(check)
            }
            return Reading(context: context, panels: [.complianceGrid: rows], seatChecks: checks)
        }
    }

    struct MacDriftHistoryPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let turns: [Turn]

        struct Turn: Decodable {
            let id: String?
            let seat: String?
            let ruleId: String?
            let kind: String?
            let fromState: String?
            let toState: String?
            let at: String?

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let seatID = identifier(seat) else {
                    throw PublishedReadingError.invalidField("turns[\(index)].seat")
                }
                guard let to = identifier(toState) else {
                    throw PublishedReadingError.invalidField("turns[\(index)].toState")
                }
                let state = try strictReportState(
                    to, field: "turns[\(index)].toState",
                    good: ["passed", "covered"],
                    bad: ["drift", "missing"],
                    unavailable: ["unproven", "unsupported", "unknown"]
                )
                let rule: String
                if let ruleId {
                    guard let validRule = identifier(ruleId) else {
                        throw PublishedReadingError.invalidField("turns[\(index)].ruleId")
                    }
                    rule = validRule
                } else {
                    rule = "rule"
                }
                let from: String
                if let fromState {
                    guard let validFrom = identifier(fromState) else {
                        throw PublishedReadingError.invalidField("turns[\(index)].fromState")
                    }
                    from = validFrom
                } else {
                    from = "unknown"
                }
                var evidence = [
                    EvidenceField("Seat", seatID),
                    EvidenceField("Rule", rule),
                    EvidenceField("Transition", "\(from) -> \(to)"),
                ]
                if let kind {
                    guard let parsedKind = SeatEvidenceKind(rawValue: kind) else {
                        throw PublishedReadingError.invalidField("turns[\(index)].kind")
                    }
                    evidence.append(EvidenceField("Category", parsedKind.title))
                }
                if let at {
                    guard let date = parseTime(at), date <= context.collected else {
                        throw PublishedReadingError.invalidField("turns[\(index)].at")
                    }
                    evidence.append(EvidenceField("Observed", formatTime(date)))
                }
                let rowID: String
                if let id {
                    guard let validID = identifier(id) else {
                        throw PublishedReadingError.invalidField("turns[\(index)].id")
                    }
                    rowID = validID
                } else {
                    rowID = String(index)
                }
                var row = context.row("mac-drift-\(rowID)",
                                      "\(seatID) · \(rule)", "\(from) -> \(to)", state, evidence: evidence)
                row.seatID = seatID
                row.ruleID = identifier(ruleId)
                return row
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(turns.count, field: "turns")
            let rows = try turns.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.driftHistory: rows])
        }
    }

    struct MacSeatActivityPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let seats: [Seat]

        // Allowlist matches design section 2 `seat-activity`: never decodes titles,
        // bot addresses, user ids or post bodies.
        struct Seat: Decodable {
            let seat: String?
            let holder: String?
            let connected: Bool?
            let paused: Bool?
            let wakesOnly: Bool?
            let wakeRunning: String?
            let isAtQuota: Bool?
            let quotaResetAt: String?
            let lastPostAt: String?
            let lastPostChannel: String?
            let leases: [Lease]?

            struct Lease: Decodable {
                let letter: String?
                let platform: String?
                let alive: Bool?
            }

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let seatID = identifier(seat) else {
                    throw PublishedReadingError.invalidField("seats[\(index)].seat")
                }
                var evidence = [EvidenceField]()
                if let holder {
                    guard let validHolder = identifier(holder) else {
                        throw PublishedReadingError.invalidField("seats[\(index)].holder")
                    }
                    evidence.append(EvidenceField("Holder", validHolder))
                }
                if let paused {
                    let pauseLabel = paused ? (wakesOnly == true ? "Wakes Only" : "Yes") : "No"
                    evidence.append(EvidenceField("Paused", pauseLabel))
                }
                if let wakeRunning {
                    guard let validWake = identifier(wakeRunning) else {
                        throw PublishedReadingError.invalidField("seats[\(index)].wakeRunning")
                    }
                    evidence.append(EvidenceField("Wake Running", validWake))
                }
                if let isAtQuota { evidence.append(EvidenceField("At Quota", isAtQuota ? "Yes" : "No")) }
                if let quotaResetAt {
                    guard let resetDate = parseTime(quotaResetAt) else {
                        throw PublishedReadingError.invalidField("seats[\(index)].quotaResetAt")
                    }
                    evidence.append(EvidenceField("Quota Reset", formatTime(resetDate)))
                }
                if let lastPostChannel {
                    guard let validChannel = label(lastPostChannel) else {
                        throw PublishedReadingError.invalidField("seats[\(index)].lastPostChannel")
                    }
                    evidence.append(EvidenceField("Last Channel", validChannel))
                }
                if let lastPostAt {
                    guard let postDate = parseTime(lastPostAt), postDate <= context.collected else {
                        throw PublishedReadingError.invalidField("seats[\(index)].lastPostAt")
                    }
                    evidence.append(EvidenceField("Last Post", formatTime(postDate)))
                }
                let leaseList = leases ?? []
                if leaseList.count > PublishedReadings.maximumNestedItems {
                    throw PublishedReadingError.invalidField("seats[\(index)].leases")
                }
                for (leaseIndex, lease) in leaseList.enumerated() {
                    guard let letter = identifier(lease.letter) else {
                        throw PublishedReadingError.invalidField("seats[\(index)].leases[\(leaseIndex)].letter")
                    }
                    guard let platform = identifier(lease.platform) else {
                        throw PublishedReadingError.invalidField("seats[\(index)].leases[\(leaseIndex)].platform")
                    }
                    let stateText = availability(lease.alive, yes: "Live", no: "Dormant")
                    evidence.append(EvidenceField(letter, "\(platform) · \(stateText)"))
                }
                let detail = availability(connected, yes: "Connected", no: "Disconnected")
                let rowState: ReadingState = (paused == true || isAtQuota == true) ? .attention : readingState(connected)
                var row = context.row("mac-seat-\(seatID)", seatID, detail, rowState, evidence: evidence)
                row.seatID = seatID
                return row
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(seats.count, field: "seats")
            let rows = try seats.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.seats: rows])
        }
    }

    struct MacControlsPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let items: [Item]

        struct Item: Decodable {
            let key: String?
            let origin: String?
            let value: String?
            let state: String?
            let ageSeconds: ReadingInteger?
            let isSecretNameOnly: Bool?

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let keyName = identifier(key) else {
                    throw PublishedReadingError.invalidField("items[\(index)].key")
                }
                var evidence = [EvidenceField]()
                if let origin {
                    guard let safeOrigin = label(origin) else {
                        throw PublishedReadingError.invalidField("items[\(index)].origin")
                    }
                    evidence.append(EvidenceField("Origin", safeOrigin))
                }
                let safeValue: String?
                if isSecretNameOnly == true {
                    safeValue = nil
                    evidence.append(EvidenceField("Value", "Redacted"))
                } else if let value {
                    guard let validVal = label(value) else {
                        throw PublishedReadingError.invalidField("items[\(index)].value")
                    }
                    safeValue = validVal
                    evidence.append(EvidenceField("Value", validVal))
                } else {
                    safeValue = nil
                }
                if let age = ageSeconds?.value {
                    evidence.append(EvidenceField("Age", "\(age) s"))
                }
                let rowState: ReadingState
                if let state {
                    rowState = try strictReportState(
                        state, field: "items[\(index)].state",
                        good: ["ok", "set", "live", "current"],
                        bad: ["stale", "missing", "error", "empty"],
                        unavailable: ["unknown", "unavailable", "unset"]
                    )
                } else {
                    rowState = .unavailable
                }
                let detail = isSecretNameOnly == true
                    ? (label(state) ?? "Secret Name Only")
                    : (safeValue ?? label(state) ?? "Unknown")
                return context.row("mac-control-\(keyName)", keyName, detail, rowState, evidence: evidence)
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(items.count, field: "items")
            let rows = try items.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.controls: rows])
        }
    }

    struct MacBearersPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let bearers: [Bearer]

        // Metadata only; one-time bearer token values are never decoded or displayed.
        struct Bearer: Decodable {
            let identity: String?
            let kind: String?
            let active: Bool?
            let expiresAt: String?
            let missingRecords: [String]?

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let id = identifier(identity) else {
                    throw PublishedReadingError.invalidField("bearers[\(index)].identity")
                }
                var evidence = [EvidenceField]()
                if let kind {
                    guard let validKind = label(kind) else {
                        throw PublishedReadingError.invalidField("bearers[\(index)].kind")
                    }
                    evidence.append(EvidenceField("Kind", validKind))
                }
                evidence.append(EvidenceField("Active", availability(active, yes: "Active", no: "Inactive")))
                if let expiresAt {
                    guard let date = parseTime(expiresAt) else {
                        throw PublishedReadingError.invalidField("bearers[\(index)].expiresAt")
                    }
                    evidence.append(EvidenceField("Expires", formatTime(date)))
                }
                let rawMissing = missingRecords ?? []
                if rawMissing.count > PublishedReadings.maximumNestedItems {
                    throw PublishedReadingError.invalidField("bearers[\(index)].missingRecords")
                }
                var missing = [String]()
                for (missIndex, entry) in rawMissing.enumerated() {
                    guard let safeEntry = label(entry) else {
                        throw PublishedReadingError.invalidField("bearers[\(index)].missingRecords[\(missIndex)]")
                    }
                    missing.append(safeEntry)
                }
                if !missing.isEmpty {
                    evidence.append(EvidenceField("Missing Records", missing.joined(separator: ", ")))
                }
                let rowState: ReadingState = (active == false || !missing.isEmpty) ? .attention : readingState(active)
                return context.row("mac-bearer-\(id)", id, availability(active, yes: "Active", no: "Inactive"),
                                   rowState, evidence: evidence)
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(bearers.count, field: "bearers")
            let rows = try bearers.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.bearers: rows])
        }
    }

    struct MacVirtualMachinesPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let machines: [Machine]

        struct Machine: Decodable {
            let id: String?
            let name: String?
            let host: String?
            let group: String?
            let state: String?

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let vmID = identifier(id) else {
                    throw PublishedReadingError.invalidField("machines[\(index)].id")
                }
                guard let name = label(name) else {
                    throw PublishedReadingError.invalidField("machines[\(index)].name")
                }
                var evidence = [EvidenceField]()
                if let host {
                    guard let validHost = identifier(host) else {
                        throw PublishedReadingError.invalidField("machines[\(index)].host")
                    }
                    evidence.append(EvidenceField("Host", validHost))
                }
                if let group {
                    guard let validGroup = label(group) else {
                        throw PublishedReadingError.invalidField("machines[\(index)].group")
                    }
                    evidence.append(EvidenceField("Group", validGroup))
                }
                let rowState: ReadingState
                if let state {
                    rowState = try strictReportState(
                        state, field: "machines[\(index)].state",
                        good: ["running", "healthy", "ready"],
                        bad: ["failed", "unhealthy", "crashed"],
                        unavailable: ["stopped", "unknown", "unavailable", "suspended"]
                    )
                } else {
                    rowState = .unavailable
                }
                return context.row("mac-vm-\(vmID)", name, label(state) ?? "Unknown", rowState, evidence: evidence)
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(machines.count, field: "machines")
            let rows = try machines.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.virtualMachines: rows])
        }
    }

    struct MacAppProcessesPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let processes: [ProcessRow]

        struct ProcessRow: Decodable {
            let pid: ReadingInteger?
            let executable: String?
            let matchBasis: String?
            let ownerService: String?
            let port: ReadingInteger?
            let state: String?

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let exec = identifier(executable) else {
                    throw PublishedReadingError.invalidField("processes[\(index)].executable")
                }
                var evidence = [EvidenceField]()
                if let pid = pid?.value { evidence.append(EvidenceField("PID", String(pid))) }
                if let matchBasis {
                    guard let basis = label(matchBasis) else {
                        throw PublishedReadingError.invalidField("processes[\(index)].matchBasis")
                    }
                    evidence.append(EvidenceField("Match Basis", basis))
                }
                let safeOwner: String?
                if let ownerService {
                    guard let owner = label(ownerService) else {
                        throw PublishedReadingError.invalidField("processes[\(index)].ownerService")
                    }
                    safeOwner = owner
                    evidence.append(EvidenceField("Owner Service", owner))
                } else {
                    safeOwner = nil
                }
                if let port = port?.value { evidence.append(EvidenceField("Port", String(port))) }
                let rowState: ReadingState
                if let state {
                    rowState = try strictReportState(
                        state, field: "processes[\(index)].state",
                        good: ["running", "ok", "listening"],
                        bad: ["orphan", "conflict", "failed"],
                        unavailable: ["stopped", "unknown", "unavailable"]
                    )
                } else {
                    rowState = .unavailable
                }
                return context.row("mac-process-\(pid?.value ?? Int64(index))-\(exec)", exec,
                                   safeOwner ?? label(state) ?? "Observed Process",
                                   rowState, evidence: evidence)
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(processes.count, field: "processes")
            let rows = try processes.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.appProcesses: rows])
        }
    }

    struct MacWorkerHealthPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let workers: [Worker]

        struct Worker: Decodable {
            let name: String?
            let state: String?
            let detail: String?

            func row(_ context: Context, index: Int) throws -> ReadingRow {
                guard let name = identifier(name) else {
                    throw PublishedReadingError.invalidField("workers[\(index)].name")
                }
                var evidence = [EvidenceField]()
                if let detail {
                    guard let validDetail = label(detail) else {
                        throw PublishedReadingError.invalidField("workers[\(index)].detail")
                    }
                    evidence.append(EvidenceField("Detail", validDetail))
                }
                let rowState: ReadingState
                if let state {
                    rowState = try strictReportState(
                        state, field: "workers[\(index)].state",
                        good: ["ok", "healthy", "reachable"],
                        bad: ["down", "failed", "unreachable", "error"],
                        unavailable: ["unknown", "unavailable", "offline"]
                    )
                } else {
                    rowState = .unavailable
                }
                return context.row("mac-worker-\(name)", name, label(state) ?? "Unknown", rowState, evidence: evidence)
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(workers.count, field: "workers")
            let rows = try workers.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(context: context, panels: [.hosts: rows])
        }
    }
}

// Matches the publisher's canonical JSON integer bound (2^53 - 1).
private struct ReadingInteger: Decodable {
    static let maximum: Int64 = 9_007_199_254_740_991
    let value: Int64

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        let number = try container.decode(Int64.self)
        // Foundation can decode an underflowing exponent as the integer zero.
        guard (0...Self.maximum).contains(number),
              try container.decode(Decimal.self) == Decimal(number) else {
            throw PublishedReadingError.malformedProjection
        }
        value = number
    }
}

private struct NumericValue: Decodable {
    private static let decimalPattern = try! NSRegularExpression(
        pattern: #"\A\+?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\z"#
    )
    let text: String

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let raw = try? container.decode(String.self) {
            guard raw.utf8.count <= 24 else { throw PublishedReadingError.malformedProjection }
            let range = NSRange(raw.startIndex..<raw.endIndex, in: raw)
            guard Self.decimalPattern.firstMatch(in: raw, range: range) != nil,
                  let number = Decimal(string: raw, locale: Locale(identifier: "en_US_POSIX")),
                  number >= 0, number <= Decimal(ReadingInteger.maximum) else {
                throw PublishedReadingError.malformedProjection
            }
            text = raw
        } else {
            text = String(try ReadingInteger(from: decoder).value)
        }
    }
}

private func identifier(_ value: String?) -> String? {
    guard let value, (1...140).contains(value.utf8.count), value != ".", value != ".." else { return nil }
    let allowed = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.@")
    return value.unicodeScalars.allSatisfy(allowed.contains) ? value : nil
}

private func label(_ value: String?) -> String? {
    guard let value, (1...140).contains(value.utf8.count) else { return nil }
    let allowed = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 -_.@():+[]?")
    return value.unicodeScalars.allSatisfy(allowed.contains) ? value : nil
}

private let publishedTimePattern = try! NSRegularExpression(
    pattern: #"\A([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,6}))?(Z|[+-]([0-9]{2}):?([0-9]{2}))\z"#
)

/// One formatter per format, built once.  A projected row with several timestamps used
/// to allocate a formatter for each one, and a formatter costs far more than the format
/// it performs.  The lock keeps the shared instance correct when a projection runs off
/// the main actor beside another one.
private let publishedTimeLock = NSLock()

private let publishedInstantFormatter = ISO8601DateFormatter()

private let publishedClockFormatter: DateFormatter = {
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US")
    formatter.timeZone = TimeZone(identifier: "America/Chicago")
    formatter.dateFormat = "MMM d, yyyy h:mm a"
    return formatter
}()

private func parseTime(_ value: String) -> Date? {
    let text = value as NSString
    guard let parts = publishedTimePattern.firstMatch(in: value, range: NSRange(location: 0, length: text.length))
    else { return nil }

    let whole = text.substring(with: parts.range(at: 1)) + "Z"
    // The round trip rejects impossible dates that Foundation may normalize.
    publishedTimeLock.lock()
    let parsed = publishedInstantFormatter.date(from: whole)
    let roundTrip = parsed.map { publishedInstantFormatter.string(from: $0) }
    publishedTimeLock.unlock()
    guard !whole.hasPrefix("0000-"), let local = parsed, roundTrip == whole else { return nil }

    let zone = text.substring(with: parts.range(at: 3))
    var offset = 0
    if zone != "Z" {
        guard let hours = Int(text.substring(with: parts.range(at: 4))), hours < 24,
              let minutes = Int(text.substring(with: parts.range(at: 5))), minutes < 60 else { return nil }
        offset = hours * 3_600 + minutes * 60
        if zone.hasPrefix("-") {
            guard offset != 0 else { return nil }
            offset = -offset
        }
    }

    let wholeSecond = local.addingTimeInterval(-TimeInterval(offset))
    let fractionRange = parts.range(at: 2)
    if fractionRange.location == NSNotFound { return wholeSecond }
    guard let fraction = TimeInterval("0." + text.substring(with: fractionRange)) else { return nil }
    let instant = wholeSecond.addingTimeInterval(fraction)
    // Preserve the publisher's microseconds even where Date has less precision.
    guard (instant.timeIntervalSince(wholeSecond) * 1_000_000).rounded() == (fraction * 1_000_000).rounded()
    else { return nil }
    return instant
}

private func formatTime(_ date: Date) -> String {
    publishedTimeLock.lock()
    defer { publishedTimeLock.unlock() }
    return publishedClockFormatter.string(from: date)
}

private func bytes(_ value: ReadingInteger?) -> String? {
    guard let value = value?.value else { return nil }
    return ByteCountFormatter.string(fromByteCount: value, countStyle: .memory)
}

private func checkCollectionCount(_ count: Int, field: String) throws {
    guard count <= PublishedReadings.maximumCollectionItems else {
        throw PublishedReadingError.invalidField(field)
    }
}

private func strictReportState(
    _ value: String,
    field: String,
    good: Set<String>,
    bad: Set<String>,
    unavailable: Set<String>
) throws -> ReadingState {
    if good.contains(value) { return .healthy }
    if bad.contains(value) { return .attention }
    if unavailable.contains(value) { return .unavailable }
    throw PublishedReadingError.invalidField(field)
}

private func reportState(
    _ value: String?, good: Set<String>, bad: Set<String>
) -> ReadingState {
    guard let value else { return .unavailable }
    if good.contains(value) { return .healthy }
    if bad.contains(value) { return .attention }
    return .unavailable
}

private func readingState(_ value: Bool?) -> ReadingState {
    guard let value else { return .unavailable }
    return value ? .healthy : .attention
}

private func availability(_ value: Bool?, yes: String, no: String) -> String {
    guard let value else { return "Unknown" }
    return value ? yes : no
}

// MARK: - Source freshness windows (read-only)

public extension PublishedReadings {
    /// The window one published source carries, or nil when the pair is not a source
    /// this phone reads.
    ///
    /// The server sources and the Mac sources keep independent windows, so a caller
    /// reads the window per source and never assumes one window for a host or a panel.
    static func freshnessWindow(host: String, source: String) -> TimeInterval? {
        guard let host = Host(rawValue: host), let source = Source(rawValue: source),
              source.supports(host: host) else { return nil }
        return source.freshnessWindow
    }
}
