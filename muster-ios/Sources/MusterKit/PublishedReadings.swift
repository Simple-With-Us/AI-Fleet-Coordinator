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
    /// The newest `collectedAt` a server allowlist envelope has claimed, and whether this
    /// phone could read it.  A refused newer envelope withdraws the one it would replace.
    private var allowlistSeen: AllowlistAttempt?

    public init() {}

    public mutating func ingest(_ metadata: PublishedReadingMetadata, payload: Data, now: Date) throws {
        let isAllowlist = metadata.host == Host.server.rawValue
            && metadata.source == Source.allowlist.rawValue
        do {
            try admit(metadata, payload: payload, now: now, tracksAllowlist: isAllowlist)
        } catch {
            // An offer never outlives the reading that named it: a newer allowlist this phone
            // cannot read withdraws the one it holds until a newer one is read.  A replayed
            // envelope is older than what was seen, and a timestamp this phone cannot trust
            // says nothing about the allowlist's content, so neither changes anything.
            if isAllowlist, let failure = error as? PublishedReadingError,
               failure != .superseded, failure != .invalidTimestamp,
               allowlistSeen.map({ metadata.collectedAt > $0.collected }) ?? true {
                allowlistSeen = AllowlistAttempt(collected: metadata.collectedAt, accepted: false)
            }
            throw error
        }
        if isAllowlist {
            allowlistSeen = AllowlistAttempt(collected: metadata.collectedAt, accepted: true)
        }
    }

    private mutating func admit(
        _ metadata: PublishedReadingMetadata, payload: Data, now: Date, tracksAllowlist: Bool
    ) throws {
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
        // A replayed allowlist is refused before it is read, so it can never withdraw the
        // reading it repeats.
        if tracksAllowlist, let seen = allowlistSeen, metadata.collectedAt <= seen.collected {
            throw PublishedReadingError.superseded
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
        let allowlist = usableAllowlist(at: now)
        let status = readings[SourceKey(host: .server, source: .status, partition: "")]
        let reporterStopped = reporterStopProven(status: status, ordered: ordered, at: now)
        func rows(_ panel: PhoneDestination) -> [ReadingRow] {
            var seen = Set<String>()
            return ordered.flatMap { reading in
                (reading.panels[panel] ?? []).compactMap { row in
                    guard seen.insert(row.id).inserted else { return nil }
                    var displayed = row
                    let subject = reading.subjects[row.id]
                    displayed.recovery = recovery(for: subject, in: reading, reporterStopped: reporterStopped)
                    displayed.controls = row.controls + projectedControls(
                        row: row, subject: subject, recovery: displayed.recovery, allowlist: allowlist, at: now
                    )
                    displayed.state = displayed.displayState(at: now)
                    return displayed
                }
            }
        }

        var snapshot = CompanionSnapshot.disconnected
        snapshot.connection = .reported
        snapshot.banner = "Read-Only Reports"
        snapshot.mac = macCard(at: now)
        snapshot.server = serverCard(at: now)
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
        snapshot.updates = rows(.serverUpdates) + updateRows(status: status, allowlist: allowlist, at: now)
        snapshot.about = aboutRows(ordered: ordered, at: now)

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
        // The widget summary is built last: its count is the Overview's own queue, which
        // reads every row the snapshot has just projected.
        if let status = readings[SourceKey(host: .server, source: .status, partition: "")] {
            let state: FleetWidgetSummary.Status
            switch snapshot.server.state {
            case .healthy: state = .reported
            case .attention: state = .attention
            case .unavailable: state = .incomplete
            }
            snapshot.serverWidgetSummary = FleetWidgetSummary(
                status: state, collectedAt: status.context.collected,
                macWord: snapshot.mac.line, macState: FleetWidgetSummary.PlaceState(snapshot.mac.state),
                serverWord: snapshot.server.line, serverState: FleetWidgetSummary.PlaceState(snapshot.server.state),
                openAttentionCount: snapshot.incidents(at: now).count
            )
        }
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
        case buildIdentity = "build-identity"
        case heartbeat = "heartbeat"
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
            case .doctor, .lanes, .buildIdentity, .heartbeat:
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
            // The design's heartbeat cadence is five minutes, on either host.
            case .heartbeat: return 5 * 60
            case .placeSummary, .fleetServices, .macAgents, .seatActivity:
                return 15 * 60
            // Published inventory follows the six-hour spool cadence. The Mac's
            // five-minute cache governs its direct, on-demand inventory reads.
            case .inventory: return 6 * 3_600
            // A build does not change while its app runs, so its identity keeps the
            // longest window this phone reads.
            case .buildIdentity: return 6 * 3_600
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
        /// What each row is the phone could act on, by row id.  A row without one carries no
        /// control of any kind.
        var subjects: [String: Subject] = [:]
        var seatChecks: [SeatCheckRecord] = []
        var audit: [TimedAudit] = []
        var paused: Bool?
        var macPlaceState: ReadingState?
        var macSummaryLine: String?
        var allowlist: Allowlist?
        var about: [ReadingRow] = []
    }

    /// The newest server allowlist envelope this phone has seen, read or refused.
    struct AllowlistAttempt: Sendable {
        let collected: Date
        let accepted: Bool
    }

    /// What a published row is, for the controls the phone may attach to it.
    enum Subject: Sendable {
        case serverUnit(unit: String, scope: String, activeState: String?)
        case coolifyApplication(uuid: String?, name: String)
        case macAgent(label: String, state: String?, installed: Bool?)
        case macService(id: String, state: String?, ownerStopped: Bool?)
        case complianceCell(needsFix: Bool)
        case driftTurn
        case knob(key: String)
        case bearer(identity: String)
        case operatorPause
    }

    /// The subject of each projected row, by row id.  A row id a reading repeats keeps the
    /// first row's subject, as the snapshot keeps the first row.
    static func subjectMap(_ projected: [(row: ReadingRow, subject: Subject)]) -> [String: Subject] {
        var subjects: [String: Subject] = [:]
        for entry in projected where subjects[entry.row.id] == nil {
            subjects[entry.row.id] = entry.subject
        }
        return subjects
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
            return try decoder.decode(AllowlistPayload.self, from: data).reading(context)
        case .buildIdentity:
            return try decoder.decode(BuildIdentityPayload.self, from: data).reading(context)
        case .heartbeat:
            return try decoder.decode(HeartbeatPayload.self, from: data).reading(context)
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
            var subjects: [String: Subject] = [:]
            // A row id the report repeats keeps the first row's subject, as the snapshot
            // keeps the first row and as the helper reads the first row with a uuid.
            let units = services?.compactMap { unit -> ReadingRow? in
                guard let projected = unit.row(context) else { return nil }
                if subjects[projected.row.id] == nil { subjects[projected.row.id] = projected.subject }
                return projected.row
            } ?? []
            let apps = coolify?.compactMap { application -> ReadingRow? in
                guard let projected = application.row(context) else { return nil }
                if subjects[projected.row.id] == nil { subjects[projected.row.id] = projected.subject }
                return projected.row
            } ?? []
            let metrics = hostMetrics?.rows(context) ?? []
            let config = files?.enumerated().compactMap { $0.element.row(context, index: $0.offset) } ?? []
            return Reading(context: context, panels: [
                .serverStatus: units + apps + metrics + config,
                .appProcesses: processes?.enumerated().compactMap { $0.element.row(context, index: $0.offset) } ?? []
            ], subjects: subjects)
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

            func row(_ context: Context) -> (row: ReadingRow, subject: Subject)? {
                guard let unit = identifier(unit) else { return nil }
                let unitScope = ["system", "user"].contains(scope ?? "") ? scope ?? "Unknown" : "Unknown"
                let status = label(activeState) ?? "Unknown"
                let evidence = [EvidenceField("Scope", unitScope), EvidenceField("Active State", status)]
                    + (label(subState).map { [EvidenceField("Substate", $0)] } ?? [])
                let state = reportState(activeState, good: ["active"], bad: ["failed", "inactive"])
                let row = context.row("server-unit-\(unitScope)-\(unit)", unit, status, state, evidence: evidence)
                return (row, .serverUnit(unit: unit, scope: unitScope, activeState: label(activeState)))
            }
        }

        struct Application: Decodable {
            let uuid: String?
            let name: String?
            let state: String?
            let cpu: NumericValue?
            let memory: NumericValue?

            func row(_ context: Context) -> (row: ReadingRow, subject: Subject)? {
                guard let name = label(name) else { return nil }
                var evidence: [EvidenceField] = []
                if let cpu = cpu?.text { evidence.append(EvidenceField("CPU", cpu)) }
                if let memory = memory?.text { evidence.append(EvidenceField("Memory", memory)) }
                let status = reportState(state, good: ["running", "running:healthy", "healthy"],
                                         bad: ["exited", "stopped", "unhealthy", "running:unhealthy"])
                let uuid = identifier(uuid)
                let row = context.row("server-app-\(uuid ?? name)", name, label(state) ?? "Unknown",
                                      status, evidence: evidence)
                return (row, .coolifyApplication(uuid: uuid, name: name))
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
            ], subjects: ["server-operator-pause": .operatorPause], paused: paused)
        }
    }

    /// The helper's own allowlist, as `muster-pub` projects it: units, agents, pm2 apps and
    /// updates with their verbs, the watched units, and whether a redeploy is allowed.
    ///
    /// The server refuses its whole file when any entry is malformed, so that a typo can
    /// never widen what is allowed.  This projection does the same: a payload that decodes
    /// but holds an entry the helper would refuse is kept as an untrusted reading, and an
    /// untrusted reading names nothing at all.
    struct AllowlistPayload: Decodable {
        let schemaVersion: Int
        let mac: Mac?
        let server: Server?

        struct Mac: Decodable {
            let agents: [Agent]?
            let pm2Apps: [Application]?
        }

        struct Agent: Decodable {
            let label: String?
            let actions: [String]?
        }

        struct Application: Decodable {
            let name: String?
            let actions: [String]?
        }

        struct Server: Decodable {
            let units: [Unit]?
            let updates: [Update]?
            let watch: [Watched]?
            let coolify: Coolify?
        }

        struct Unit: Decodable {
            let unit: String?
            let scope: String?
            let actions: [String]?
        }

        struct Update: Decodable {
            let name: String?
            let unit: String?
            let scope: String?
        }

        struct Watched: Decodable {
            let unit: String?
            let scope: String?
        }

        struct Coolify: Decodable {
            /// Nil when the key is absent.  The helper refuses a null, which `isNull` keeps
            /// apart from an absent key.
            let redeploy: Bool?
            let isNull: Bool

            enum CodingKeys: String, CodingKey { case redeploy }

            init(from decoder: Decoder) throws {
                let container = try decoder.container(keyedBy: CodingKeys.self)
                isNull = try container.contains(.redeploy) && container.decodeNil(forKey: .redeploy)
                redeploy = isNull ? nil : try container.decodeIfPresent(Bool.self, forKey: .redeploy)
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            let agents = mac?.agents ?? []
            let applications = mac?.pm2Apps ?? []
            let units = server?.units ?? []
            let updates = server?.updates ?? []
            let watch = server?.watch ?? []
            for count in [agents.count, applications.count, units.count, updates.count, watch.count] {
                try checkCollectionCount(count, field: "ops-allowlist")
            }
            // Each entry's actions list is its own collection:  bound it before the
            // allowlist builder walks or copies it.
            for (field, lists) in [
                ("ops-allowlist.mac.agents.actions", agents.map(\.actions)),
                ("ops-allowlist.mac.pm2Apps.actions", applications.map(\.actions)),
                ("ops-allowlist.server.units.actions", units.map(\.actions)),
            ] {
                for actions in lists where (actions?.count ?? 0) > PublishedReadings.maximumNestedItems {
                    throw PublishedReadingError.invalidField(field)
                }
            }
            return Reading(context: context, allowlist: Allowlist(
                agents: agents, applications: applications, units: units,
                updates: updates, watch: watch, coolify: server?.coolify
            ))
        }
    }

    /// What the verified allowlist names, in the helper's own terms.
    struct Allowlist: Sendable {
        struct Grant: Sendable {
            let name: String
            let scope: String?
            /// The helper's three verbs, in its order, with none the entry did not name.
            let verbs: [String]
        }

        struct UpdateRoute: Sendable {
            let name: String
            let unit: String
            let scope: String
        }

        let isTrusted: Bool
        let macAgents: [Grant]
        let pm2Apps: [Grant]
        let serverUnits: [Grant]
        let updates: [UpdateRoute]
        let redeploy: Bool

        init(
            agents: [AllowlistPayload.Agent], applications: [AllowlistPayload.Application],
            units: [AllowlistPayload.Unit], updates: [AllowlistPayload.Update],
            watch: [AllowlistPayload.Watched], coolify: AllowlistPayload.Coolify?
        ) {
            var trusted = true
            func verbs(_ raw: [String]?) -> [String] {
                guard let raw, !raw.isEmpty, raw.allSatisfy({ ["start", "stop", "restart"].contains($0) }) else {
                    trusted = false
                    return []
                }
                let named = Set(raw)
                return ["start", "stop", "restart"].filter(named.contains)
            }
            func scope(_ raw: String?) -> String? {
                guard let raw, ["system", "user"].contains(raw) else {
                    trusted = false
                    return nil
                }
                return raw
            }
            func unique(_ name: String, _ seen: inout Set<String>) -> Bool {
                guard seen.insert(name).inserted else {
                    trusted = false
                    return false
                }
                return true
            }

            var agentNames: Set<String> = []
            macAgents = agents.map { entry in
                guard let label = entry.label, isLaunchAgentLabel(label), unique(label, &agentNames) else {
                    trusted = false
                    return Grant(name: "", scope: nil, verbs: [])
                }
                return Grant(name: label, scope: nil, verbs: verbs(entry.actions))
            }
            var applicationNames: Set<String> = []
            pm2Apps = applications.map { entry in
                guard let name = entry.name, isPM2Name(name), unique(name, &applicationNames) else {
                    trusted = false
                    return Grant(name: "", scope: nil, verbs: [])
                }
                return Grant(name: name, scope: nil, verbs: verbs(entry.actions))
            }
            var unitNames: Set<String> = []
            var unitScopes: [String: String] = [:]
            serverUnits = units.map { entry in
                guard let unit = entry.unit, isUnitName(unit), unique(unit, &unitNames),
                      let unitScope = scope(entry.scope) else {
                    trusted = false
                    return Grant(name: "", scope: nil, verbs: [])
                }
                unitScopes[unit] = unitScope
                return Grant(name: unit, scope: unitScope, verbs: verbs(entry.actions))
            }
            // A watched unit is read and granted nothing.  One name in two scopes is a file
            // the helper refuses, because a status request could not tell which it asked about.
            var watched: [String: String] = [:]
            for entry in watch {
                guard let unit = entry.unit, isUnitName(unit), let unitScope = scope(entry.scope),
                      watched[unit] == nil || watched[unit] == unitScope,
                      unitScopes[unit] == nil || unitScopes[unit] == unitScope else {
                    trusted = false
                    continue
                }
                watched[unit] = unitScope
            }
            var updateNames: Set<String> = []
            self.updates = updates.map { entry in
                guard let name = entry.name, isUpdateName(name), unique(name, &updateNames),
                      let unit = entry.unit, isUnitName(unit), unit.hasSuffix(".service"),
                      let updateScope = scope(entry.scope) else {
                    trusted = false
                    return UpdateRoute(name: "", unit: "", scope: "")
                }
                return UpdateRoute(name: name, unit: unit, scope: updateScope)
            }
            if coolify?.isNull == true { trusted = false }
            redeploy = coolify?.redeploy == true
            isTrusted = trusted
        }
    }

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

            func row(_ context: Context, index: Int) throws -> (row: ReadingRow, subject: Subject) {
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
                let row = context.row("mac-service-\(id)", title, safeDetail ?? label(state) ?? "Unknown",
                                      rowState, evidence: evidence)
                return (row, .macService(id: id, state: state, ownerStopped: ownerStopped))
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(services.count, field: "services")
            let projected = try services.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(
                context: context, panels: [.services: projected.map(\.row)],
                subjects: PublishedReadings.subjectMap(projected)
            )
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

            func row(_ context: Context, index: Int) throws -> (row: ReadingRow, subject: Subject) {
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
                let row = context.row("mac-agent-\(id)", id,
                                      label(state) ?? availability(installed, yes: "Installed", no: "Absent"),
                                      rowState, evidence: evidence)
                return (row, .macAgent(label: id, state: state, installed: installed))
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(agents.count, field: "agents")
            let projected = try agents.enumerated().map { try $0.element.row(context, index: $0.offset) }
            return Reading(
                context: context, panels: [.macAgents: projected.map(\.row)],
                subjects: PublishedReadings.subjectMap(projected)
            )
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

            func project(_ context: Context, index: Int) throws -> (ReadingRow, SeatCheckRecord, Subject) {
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
                return (row, SeatCheckRecord(seatID: seatID, check: check),
                        .complianceCell(needsFix: evidenceState == .drift || evidenceState == .missing))
            }
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            try checkCollectionCount(cells.count, field: "cells")
            var rows = [ReadingRow]()
            var checks = [SeatCheckRecord]()
            var subjects: [String: Subject] = [:]
            for (index, cell) in cells.enumerated() {
                let (row, check, subject) = try cell.project(context, index: index)
                rows.append(row)
                checks.append(check)
                if subjects[row.id] == nil { subjects[row.id] = subject }
            }
            return Reading(context: context, panels: [.complianceGrid: rows], subjects: subjects, seatChecks: checks)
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
            var subjects: [String: Subject] = [:]
            for row in rows where subjects[row.id] == nil { subjects[row.id] = .driftTurn }
            return Reading(context: context, panels: [.driftHistory: rows], subjects: subjects)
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
            var subjects: [String: Subject] = [:]
            // `row` has refused an unreadable key already, so a row's title is its safe key.
            for row in rows where subjects[row.id] == nil { subjects[row.id] = .knob(key: row.title) }
            return Reading(context: context, panels: [.controls: rows], subjects: subjects)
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
            var subjects: [String: Subject] = [:]
            // `row` has refused an unreadable identity already, so a row's title is its safe identity.
            for row in rows where subjects[row.id] == nil { subjects[row.id] = .bearer(identity: row.title) }
            return Reading(context: context, panels: [.bearers: rows], subjects: subjects)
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
                        bad: ["down", "failed", "unreachable", "error", "warn", "warning", "degraded"],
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

// MARK: - Controls, recovery, Server Updates and About from published readings

private extension PublishedReadings {
    /// The unit that writes the server's report.  The reporter's own script names it
    /// `SELF_TIMER` and the Mac names it `OpsNames.reportTimerUnit`; the report this phone
    /// reads accepts no other tool.
    static let reportingTimerUnit = "fleet-server-status.timer"
    /// The Mac registry's id for the BotFleet Server service, whose direct route is not remote.
    static let botFleetServerServiceID = "app.botfleet.server"

    /// The allowlist a row's controls are read from, or nil when none may be read.
    ///
    /// Nothing is attached to any row without it: a phone that cannot verify what the helper
    /// allows offers nothing and says nothing about actions.
    func usableAllowlist(at now: Date) -> Allowlist? {
        guard let seen = allowlistSeen, seen.accepted,
              let reading = readings[SourceKey(host: .server, source: .allowlist, partition: "")],
              let list = reading.allowlist, list.isTrusted,
              reading.context.stamp.isCurrent(at: now) else { return nil }
        return list
    }

    /// True when the server's report proves that its own reporter stopped.
    ///
    /// Elapsed time alone never proves it.  Either the current report says its own timer is
    /// stopped, or the report is past its window while another producer on the same host has
    /// published a current reading: the server answered, and its report stopped.
    func reporterStopProven(status: Reading?, ordered: [Reading], at now: Date) -> Bool {
        guard let status, status.context.host == .server, status.context.source == .status else { return false }
        if status.context.stamp.isCurrent(at: now) {
            return status.subjects.values.contains { subject in
                guard case .serverUnit(let unit, let scope, let activeState) = subject else { return false }
                return unit == Self.reportingTimerUnit && scope == "user"
                    && ["inactive", "failed"].contains(activeState ?? "")
            }
        }
        // A report dated ahead of the phone's clock is a clock problem, not a stopped reporter.
        guard now.timeIntervalSince(status.context.collected) > status.context.source.freshnessWindow else {
            return false
        }
        return ordered.contains { probe in
            probe.context.host == .server
                && probe.context.source != .status
                // The Operator's own claim is not the server host answering.
                && probe.context.source != .operatorStatus
                && probe.context.stamp.isCurrent(at: now)
        }
    }

    /// The recovery a row carries: only the stopped reporter's own row, and only when proven.
    func recovery(for subject: Subject?, in reading: Reading, reporterStopped: Bool) -> ReportRecovery? {
        guard reporterStopped, reading.context.host == .server, reading.context.source == .status,
              case .serverUnit(let unit, let scope, _)? = subject,
              unit == Self.reportingTimerUnit, scope == "user" else { return nil }
        return .reporterStopped
    }

    /// The controls a published row carries at `now`.
    ///
    /// A runnable control exists only for a verb the verified allowlist names for that exact
    /// host and target, and only while the row's own reading is current.  Everything the
    /// design lists as not remote carries its reason and nothing runnable.
    func projectedControls(
        row: ReadingRow, subject: Subject?, recovery: ReportRecovery?, allowlist: Allowlist?, at now: Date
    ) -> [ControlOffer] {
        guard let subject, let allowlist else { return [] }
        let isCurrent = row.observation?.isCurrent(at: now) == true
        switch subject {
        case .serverUnit(let unit, let scope, _):
            guard let grant = allowlist.serverUnits.first(where: { $0.name == unit && $0.scope == scope }) else {
                return []
            }
            let name = unitTitle(unit)
            if recovery != nil {
                // Only a proven reporter failure offers its narrow repair: the stopped
                // reporter's own restart and its logs, and nothing else on that row.
                guard recovery == .reporterStopped else { return [] }
                var repair: [ControlOffer] = []
                if grant.verbs.contains("restart") { repair.append(unitOffer("restart", row.id, name)) }
                repair.append(logsOffer(row.id, name))
                return repair
            }
            guard isCurrent else { return [] }
            var offers = grant.verbs.map { unitOffer($0, row.id, name) }
            // Restarting the reporter is the repair for a proven stop, so without proof it
            // is not offered at all.
            if unit == Self.reportingTimerUnit { offers.removeAll { $0.id.hasSuffix("/restart") } }
            offers.append(logsOffer(row.id, name))
            return offers
        case .coolifyApplication:
            // Redeploy is not offered.  The helper redeploys only a Coolify row whose
            // `type` is an application, whose uuid came from a Coolify label and whose
            // status is live, and the published row carries none of those three:  it holds
            // a name, a uuid and a state.  Offering on a guess would put a control on a
            // database row that the helper can only refuse at plan time.  The subject stays,
            // so the offer can return when the projection carries the row's type.
            return []
        case .macAgent(let label, let state, let installed):
            if ControlPolicy.namesHogHunter(label) {
                return [ControlPolicy.offer(
                    id: "agent/\(row.id)/stop", title: "Stop Hog Hunter", place: "On The Mac",
                    risk: "Not available on the phone."
                )]
            }
            guard let grant = allowlist.macAgents.first(where: { $0.name == label }) else {
                return [ControlPolicy.offer(
                    id: "unlisted/agent/\(row.id)", title: "Start, Stop, Or Restart \(label)",
                    place: "On The Mac", risk: "Not available on the phone."
                )]
            }
            // The Mac offers lifecycle verbs by what launchd reported, and only for an agent
            // the report shows installed.
            guard isCurrent, installed == true else { return [] }
            let eligible: [String]
            switch state {
            case "running": eligible = ["stop", "restart"]
            case "loaded": eligible = ["start", "stop"]
            case "unloaded": eligible = ["start"]
            default: eligible = []
            }
            return eligible.filter(grant.verbs.contains).map { macOffer("agent", $0, row.id, label) }
        case .macService(let id, let state, let ownerStopped):
            if id == Self.botFleetServerServiceID {
                return [ControlPolicy.offer(
                    id: "direct-route/\(row.id)", title: "Start, Stop, Or Restart BotFleet Server",
                    place: "On The Mac", risk: "Not available on the phone."
                )]
            }
            guard let grant = allowlist.pm2Apps.first(where: { $0.name == id }) else {
                return [ControlPolicy.offer(
                    id: "unlisted/service/\(row.id)", title: "Start, Stop, Or Restart \(row.title)",
                    place: "On The Mac", risk: "Not available on the phone."
                )]
            }
            // A stop the owner asked for is preserved: the phone never starts it again.
            guard isCurrent, ownerStopped == false else { return [] }
            let eligible: [String]
            switch state {
            case "running", "online", "ok", "healthy": eligible = ["stop", "restart"]
            case "stopped", "errored", "failed", "degraded": eligible = ["start"]
            default: eligible = []
            }
            return eligible.filter(grant.verbs.contains).map { macOffer("service", $0, row.id, row.title) }
        case .complianceCell(let needsFix):
            guard needsFix else { return [] }
            return [ControlPolicy.offer(
                id: "grid/\(row.id)/fix", title: "Send Fix To Mac", place: "On The Mac", risk: "Stays on the Mac."
            )]
        case .driftTurn:
            return [ControlPolicy.offer(
                id: "history/clear", title: "Clear History", place: "On The Mac", risk: "Stays on the Mac."
            )]
        case .knob(let key):
            return [ControlPolicy.offer(
                id: "knob/\(row.id)/set", title: "Change \(key)", place: "Across The Fleet",
                risk: "Knob writes stay off the phone."
            )]
        case .bearer(let identity):
            return [ControlPolicy.offer(
                id: "bearer/\(row.id)/rotate", title: "Rotate \(identity)", place: "On The Mac",
                risk: "Stays on the Mac."
            )]
        case .operatorPause:
            // Pause Wakes and Resume are not offered: no allowlist the phone reads names a
            // listener verb, and the design keeps them for the sample until they are scoped.
            return [
                ControlPolicy.offer(
                    id: "test-wake/operator", title: "Test Wake", place: "On The Server", risk: "Stays on the Mac."
                ),
                ControlPolicy.offer(
                    id: "settings/operator", title: "Edit Operator Settings", place: "On The Server",
                    risk: "Stays on the Mac."
                ),
            ]
        }
    }

    private func unitOffer(_ verb: String, _ rowID: String, _ name: String) -> ControlOffer {
        let title: String
        let risk: String
        switch verb {
        case "start":
            title = "Start \(name)"
            risk = "Starts \(name) on the server."
        case "stop":
            title = "Stop \(name)"
            risk = "Needs a second tap.\u{00A0} Stops \(name) on the server."
        default:
            title = "Restart \(name)"
            risk = "Stops \(name) on the server and starts it again."
        }
        return ControlPolicy.offer(id: "unit/\(rowID)/\(verb)", title: title, place: "On The Server", risk: risk)
    }

    private func logsOffer(_ rowID: String, _ name: String) -> ControlOffer {
        ControlPolicy.offer(
            id: "unit/\(rowID)/logs", title: "Read Logs", place: "On The Server",
            risk: "Reads the last journal lines of \(name).\u{00A0} Shown once, then discarded."
        )
    }

    private func macOffer(_ kind: String, _ verb: String, _ rowID: String, _ name: String) -> ControlOffer {
        let title: String
        let risk: String
        switch verb {
        case "start":
            title = "Start \(name)"
            risk = "Starts \(name) on the Mac."
        case "stop":
            title = "Stop \(name)"
            risk = "Stops \(name) on the Mac."
        default:
            title = "Restart \(name)"
            risk = "Stops \(name) on the Mac and starts it again."
        }
        return ControlPolicy.offer(id: "\(kind)/\(rowID)/\(verb)", title: title, place: "On The Mac", risk: risk)
    }

    /// The Mac's own name for a server unit, where it has one.
    private func unitTitle(_ unit: String) -> String {
        switch unit {
        case Self.reportingTimerUnit: return "Server Report Timer"
        case "fleet-cli-git-update.timer": return "Fleet Tools Update Timer"
        default: return unit
        }
    }

    /// Server Updates, from what the report and the allowlist genuinely carry.
    ///
    /// A row exists only for an update the allowlist names whose unit the server's report
    /// carries, so its state is the report's own.  Neither reading carries a completion
    /// receipt, so none is shown: an accepted request alone never settles an update.
    func updateRows(status: Reading?, allowlist: Allowlist?, at now: Date) -> [ReadingRow] {
        guard let allowlist, let status, status.context.host == .server, status.context.source == .status else {
            return []
        }
        return allowlist.updates.compactMap { update in
            let reported = status.subjects.values.first { subject in
                guard case .serverUnit(let unit, let scope, _) = subject else { return false }
                return unit == update.unit && scope == update.scope
            }
            guard case .serverUnit(_, _, let activeState?)? = reported else { return nil }
            let detail: String
            let state: ReadingState
            switch activeState {
            case "inactive":
                detail = "Idle"
                state = .healthy
            case "active", "activating", "reloading":
                detail = "Update Running"
                state = .healthy
            case "failed":
                detail = "Last Run Failed"
                state = .attention
            default:
                detail = "Unknown"
                state = .unavailable
            }
            var row = status.context.row(
                "server-update-\(update.name)", update.name, detail, state,
                evidence: [EvidenceField("Unit", update.unit), EvidenceField("Scope", update.scope)]
            )
            // The helper refuses a stale report and a busy update.  It treats an inactive or
            // failed oneshot unit as idle, and the phone reads the same two words.  A
            // system-scope update runs only through the helper's one approved route, so the
            // phone offers no other one.
            let approvedRoute = update.scope != "system"
                || (update.name == "fleet-cli" && update.unit == "fleet-cli-git-update.service")
            if status.context.stamp.isCurrent(at: now), approvedRoute,
               ["inactive", "failed"].contains(activeState) {
                row.controls = [ControlPolicy.offer(
                    id: "update/\(row.id)", title: "Run Update", place: "On The Server",
                    risk: "Starts the \(update.name) update on the server."
                )]
            }
            row.state = row.displayState(at: now)
            return row
        }
    }

    /// About: what the phone is connected to, and the identity and heartbeat readings when
    /// a publisher sends them.  A phone with any reading is never "No paired host".
    func aboutRows(ordered: [Reading], at now: Date) -> [ReadingRow] {
        let macCount = ordered.filter { $0.context.host == .mac }.count
        let serverCount = ordered.count - macCount
        let currentCount = ordered.filter { $0.context.stamp.isCurrent(at: now) }.count
        let reported: String
        switch (macCount > 0, serverCount > 0) {
        case (true, true): reported = "The Mac and the server have reported."
        case (true, false): reported = "The Mac has reported."
        case (false, true): reported = "The server has reported."
        case (false, false): reported = ""
        }
        let detail = currentCount == 0
            ? "Connected.\u{00A0} No reading is current."
            : "Connected.\u{00A0} \(reported)"
        var connection = ReadingRow(
            id: "about-connection", title: "Connection", detail: detail,
            state: currentCount == 0 ? .unavailable : .healthy, source: "This phone"
        )
        func readings(_ count: Int) -> String {
            count == 0 ? "No reading" : (count == 1 ? "1 reading" : "\(count) readings")
        }
        connection.evidence = [
            EvidenceField("Mac", readings(macCount)), EvidenceField("Server", readings(serverCount)),
        ]
        let identities = ordered.flatMap { reading in
            reading.about.map { row -> ReadingRow in
                var displayed = row
                displayed.state = row.displayState(at: now)
                return displayed
            }
        }
        return [connection] + identities
    }

    /// What a build was made from: versions, hashes, times and commits (design, Readings And
    /// Projections).  No publisher sends this source yet, so the shape is the contract a
    /// publisher has to meet, and a field that is not exactly this shape refuses the reading.
    struct BuildIdentityPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let product: String?
        let version: String?
        let build: String?
        let commit: String?
        let commitAt: String?
        let channel: String?
        let checkout: Checkout?
        let contract: String?

        struct Checkout: Decodable {
            let root: String?
            let commit: String?
            let branch: String?
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            func safeLabel(_ value: String?, _ field: String) throws -> String? {
                guard let value else { return nil }
                guard let safe = label(value) else {
                    throw PublishedReadingError.invalidField("build-identity.\(field)")
                }
                return safe
            }
            func safeIdentifier(_ value: String?, _ field: String) throws -> String? {
                guard let value else { return nil }
                guard let safe = identifier(value) else {
                    throw PublishedReadingError.invalidField("build-identity.\(field)")
                }
                return safe
            }
            func safeCommit(_ value: String?, _ field: String) throws -> String? {
                guard let value else { return nil }
                guard isCommit(value) else { throw PublishedReadingError.invalidField("build-identity.\(field)") }
                return value
            }

            let productName = try safeLabel(product, "product")
            let versionText = try safeLabel(version, "version")
            let buildText = try safeIdentifier(build, "build")
            let commitText = try safeCommit(commit, "commit")
            var committedAt: Date?
            if let commitAt {
                guard let date = parseTime(commitAt), date <= context.collected else {
                    throw PublishedReadingError.invalidField("build-identity.commitAt")
                }
                committedAt = date
            }
            var channelWord: String?
            if let channel {
                guard let word = ["release": "Release", "main": "Main", "lane": "Lane",
                                  "development": "Development"][channel] else {
                    throw PublishedReadingError.invalidField("build-identity.channel")
                }
                channelWord = word
            }
            var contractText: String?
            if let contract {
                guard isContractName(contract) else {
                    throw PublishedReadingError.invalidField("build-identity.contract")
                }
                contractText = contract
            }
            var checkoutText: String?
            if let checkout {
                var folder: String?
                if let root = checkout.root {
                    // Only a rooted name the design allows, and only its last component, is
                    // ever shown.
                    guard let name = rootedName(root) else {
                        throw PublishedReadingError.invalidField("build-identity.checkout.root")
                    }
                    folder = name
                }
                let checkoutCommit = try safeCommit(checkout.commit, "checkout.commit")
                let branch = try safeIdentifier(checkout.branch, "checkout.branch")
                if folder != nil || checkoutCommit != nil || branch != nil {
                    var words = [folder ?? "Checkout"]
                    if let checkoutCommit { words.append("at \(shortCommit(checkoutCommit))") }
                    if let branch { words.append("on \(branch)") }
                    checkoutText = words.joined(separator: " ")
                }
            }

            // The Mac's own line: `Muster 0.1.0, Build 202611051530, Commit abc1234`.
            let head: String?
            switch (productName, versionText) {
            case let (product?, version?): head = "\(product) \(version)"
            case let (product?, nil): head = product
            case let (nil, version?): head = version
            case (nil, nil): head = nil
            }
            let parts = [
                head, buildText.map { "Build \($0)" }, commitText.map { "Commit \(shortCommit($0))" }
            ].compactMap { $0 }
            var evidence: [EvidenceField] = []
            if let productName { evidence.append(EvidenceField("Product", productName)) }
            if let versionText { evidence.append(EvidenceField("Version", versionText)) }
            if let buildText { evidence.append(EvidenceField("Build", buildText)) }
            if let commitText { evidence.append(EvidenceField("Commit", commitText)) }
            if let committedAt { evidence.append(EvidenceField("Committed", formatTime(committedAt))) }
            if let channelWord { evidence.append(EvidenceField("Source", channelWord)) }
            if let checkoutText { evidence.append(EvidenceField("Checkout", checkoutText)) }
            if let contractText { evidence.append(EvidenceField("Contract", contractText)) }
            let row = context.row(
                "\(context.host.rawValue)-about-build", context.host == .mac ? "Muster Build" : "Server Build",
                parts.isEmpty ? "Not Recorded" : parts.joined(separator: ", "), .healthy, evidence: evidence
            )
            return Reading(context: context, about: [row])
        }
    }

    /// A publisher's heartbeat: when it last reported, and the trust list it holds (design,
    /// The Spool).  No publisher sends this source as a reading yet, so the shape is the
    /// contract a publisher has to meet; its trust-list fields name the same facts as the
    /// helper's signed acknowledgement.
    struct HeartbeatPayload: Decodable {
        let schemaVersion: Int
        let generatedAt: String
        let publisher: String?
        let trustListVersion: ReadingInteger?
        let trustListSHA256: String?
        let signedByCurrentKey: Bool?
        let closed: Bool?
        /// The acknowledgement the schema requires beside the publisher's own trust state:
        /// the list version the helper holds (null when it holds none), the final refusals
        /// (always empty until the reopen machinery is settled) and when it acknowledged.
        let helperTrustListVersion: ReadingInteger?
        let finalRefusals: [String]
        let at: String

        enum CodingKeys: String, CodingKey {
            case schemaVersion, generatedAt, publisher, trustListVersion, trustListSHA256
            case signedByCurrentKey, closed, helperTrustListVersion, finalRefusals, at
        }

        init(from decoder: Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            // An absent acknowledgement field is not a null one:  a partial heartbeat must
            // never read as a complete one.
            guard container.contains(.helperTrustListVersion), container.contains(.finalRefusals),
                  container.contains(.at) else {
                throw PublishedReadingError.invalidField("heartbeat.acknowledgement")
            }
            schemaVersion = try container.decode(Int.self, forKey: .schemaVersion)
            generatedAt = try container.decode(String.self, forKey: .generatedAt)
            publisher = try container.decodeIfPresent(String.self, forKey: .publisher)
            trustListVersion = try container.decodeIfPresent(ReadingInteger.self, forKey: .trustListVersion)
            trustListSHA256 = try container.decodeIfPresent(String.self, forKey: .trustListSHA256)
            signedByCurrentKey = try container.decodeIfPresent(Bool.self, forKey: .signedByCurrentKey)
            closed = try container.decodeIfPresent(Bool.self, forKey: .closed)
            helperTrustListVersion = try container.decodeIfPresent(ReadingInteger.self, forKey: .helperTrustListVersion)
            finalRefusals = try container.decode([String].self, forKey: .finalRefusals)
            at = try container.decode(String.self, forKey: .at)
        }

        func reading(_ context: Context) throws -> Reading {
            guard schemaVersion == 1 else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)
            guard finalRefusals.isEmpty else {
                throw PublishedReadingError.invalidField("heartbeat.finalRefusals")
            }
            guard let acknowledgedAt = parseTime(at) else {
                throw PublishedReadingError.invalidField("heartbeat.at")
            }
            var publisherName: String?
            if let publisher {
                guard let safe = identifier(publisher) else {
                    throw PublishedReadingError.invalidField("heartbeat.publisher")
                }
                publisherName = safe
            }
            var hash: String?
            if let trustListSHA256 {
                guard isSHA256(trustListSHA256) else {
                    throw PublishedReadingError.invalidField("heartbeat.trustListSHA256")
                }
                hash = trustListSHA256
            }
            var evidence: [EvidenceField] = []
            if let publisherName { evidence.append(EvidenceField("Publisher", publisherName)) }
            if let version = trustListVersion?.value {
                evidence.append(EvidenceField("Trust List Version", String(version)))
            }
            if let hash { evidence.append(EvidenceField("Trust List Hash", hash)) }
            if let signedByCurrentKey {
                evidence.append(EvidenceField("Signed By Current Key", signedByCurrentKey ? "Yes" : "No"))
            }
            if let closed { evidence.append(EvidenceField("Closed", closed ? "Yes" : "No")) }
            evidence.append(EvidenceField(
                "Helper Trust List Version", helperTrustListVersion.map { String($0.value) } ?? "None"
            ))
            evidence.append(EvidenceField("Acknowledged", formatTime(acknowledgedAt)))

            let isMac = context.host == .mac
            let row = context.row(
                "\(context.host.rawValue)-about-heartbeat", isMac ? "Bridge" : "Server Publisher",
                isMac ? "The Mac's bridge last reported \(formatTime(context.collected))."
                    : "The server's publisher last reported \(formatTime(context.collected)).",
                .healthy, evidence: evidence
            )
            return Reading(context: context, about: [row])
        }
    }
}

// The helper's own name patterns (`fleet-ops-control.py`), mirrored so that a name the
// helper would refuse never reaches a control.
private func isAlphanumeric(_ character: Character) -> Bool {
    guard let code = character.asciiValue else { return false }
    return (0x41...0x5A).contains(code) || (0x61...0x7A).contains(code) || (0x30...0x39).contains(code)
}

private func isLowerAlphanumeric(_ character: Character) -> Bool {
    guard let code = character.asciiValue else { return false }
    return (0x61...0x7A).contains(code) || (0x30...0x39).contains(code)
}

private func isLaunchAgentLabel(_ value: String) -> Bool {
    let characters = Array(value)
    guard (1...127).contains(characters.count), let first = characters.first, isAlphanumeric(first) else {
        return false
    }
    return characters.dropFirst().allSatisfy { isAlphanumeric($0) || "._-".contains($0) }
}

private func isPM2Name(_ value: String) -> Bool {
    let characters = Array(value)
    guard (1...64).contains(characters.count), let first = characters.first, isLowerAlphanumeric(first) else {
        return false
    }
    return characters.dropFirst().allSatisfy { isLowerAlphanumeric($0) || "._-".contains($0) }
}

private func isUnitName(_ value: String) -> Bool {
    let suffix = value.hasSuffix(".service") ? ".service" : (value.hasSuffix(".timer") ? ".timer" : nil)
    guard let suffix else { return false }
    let stem = Array(value.dropLast(suffix.count))
    guard (1...121).contains(stem.count), let first = stem.first, isAlphanumeric(first) else { return false }
    return stem.dropFirst().allSatisfy { isAlphanumeric($0) || "_.-".contains($0) }
}

private func isUpdateName(_ value: String) -> Bool {
    let characters = Array(value)
    guard (1...64).contains(characters.count), let first = characters.first, isLowerAlphanumeric(first) else {
        return false
    }
    return characters.dropFirst().allSatisfy { isLowerAlphanumeric($0) || $0 == "-" }
}

private func isCommit(_ value: String) -> Bool {
    value.count == 40 && value.allSatisfy { $0.isASCII && (($0 >= "0" && $0 <= "9") || ($0 >= "a" && $0 <= "f")) }
}

private func isSHA256(_ value: String) -> Bool {
    value.count == 64 && value.allSatisfy { $0.isASCII && (($0 >= "0" && $0 <= "9") || ($0 >= "a" && $0 <= "f")) }
}

/// A contract name in the fleet's own shape, `muster-reading/1`: lower-case words joined by
/// hyphens, one slash, and a version without a leading zero.  Nothing else is a name, so no
/// path can pass as one.
private func isContractName(_ value: String) -> Bool {
    let parts = value.split(separator: "/", omittingEmptySubsequences: false)
    guard parts.count == 2, let word = parts.first, let version = parts.last,
          let first = word.first, first.isASCII, ("a"..."z").contains(first),
          word.allSatisfy({ isLowerAlphanumeric($0) || $0 == "-" }),
          (1...9).contains(version.count), let digit = version.first, digit != "0",
          version.allSatisfy({ $0.isASCII && $0.isNumber }) else { return false }
    return true
}

private func shortCommit(_ value: String) -> String {
    String(value.prefix(7))
}

/// The last component of a path under a root the design allows, or nil for anything else.
/// A component that is empty, `.` or `..`, or holds a backslash is not a rooted name.
private func rootedName(_ value: String) -> String? {
    let parts = value.split(separator: "/", omittingEmptySubsequences: false)
    guard let root = parts.first, ["~", "$CHECKOUT", "$LANES", "$CODE"].contains(String(root)),
          parts.count > 1, parts.dropFirst().allSatisfy({ !$0.isEmpty && $0 != "." && $0 != ".."
              && !$0.contains("\\") }) else { return nil }
    return parts.last.flatMap { identifier(String($0)) }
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
