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
    case superseded
}

/// In-memory read model for opened schema-1 server publisher projections.
/// The caller owns envelope authentication, key custody and any durable replay tracking.
public struct PublishedReadings: Sendable {
    static var serverStatusLifetime: TimeInterval { Source.status.freshnessWindow }

    private var readings: [SourceKey: Reading] = [:]

    public init() {}

    public mutating func ingest(_ metadata: PublishedReadingMetadata, payload: Data, now: Date) throws {
        guard metadata.host == "server", metadata.schema == 1, let source = Source(rawValue: metadata.source) else {
            throw PublishedReadingError.unsupported
        }
        guard metadata.collectedAt.timeIntervalSince1970.isFinite,
              metadata.publishedAt.timeIntervalSince1970.isFinite,
              metadata.publishedAt >= metadata.collectedAt,
              metadata.publishedAt <= now.addingTimeInterval(60) else {
            throw PublishedReadingError.invalidTimestamp
        }
        let context = Context(source: source, collected: metadata.collectedAt)
        let reading: Reading
        do {
            reading = try project(payload, context: context)
        } catch let error as PublishedReadingError {
            throw error
        } catch {
            throw PublishedReadingError.malformedProjection
        }
        let key = SourceKey(source: source, partition: reading.partition)
        if let prior = readings[key], metadata.collectedAt <= prior.context.collected {
            throw PublishedReadingError.superseded
        }
        readings[key] = reading
    }

    public func snapshot(at now: Date) -> CompanionSnapshot {
        guard !readings.isEmpty else { return .disconnected }
        let ordered = readings.values.sorted { left, right in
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
        snapshot.mac = PlaceCard(state: .unavailable, line: "No Mac Report", source: "No reading")
        snapshot.server = serverCard(at: now)
        if let status = readings[SourceKey(source: .status, partition: "")] {
            let state: FleetWidgetSummary.Status
            switch snapshot.server.state {
            case .healthy: state = .reported
            case .attention: state = .attention
            case .unavailable: state = .incomplete
            }
            snapshot.serverWidgetSummary = FleetWidgetSummary(status: state, collectedAt: status.context.collected)
        }
        snapshot.verdict = "No Fleet Verdict"
        snapshot.refreshedNote = "Report times are shown with each reading."
        snapshot.units = rows(.serverStatus)
        snapshot.resources = rows(.serverResourceLimits)
        snapshot.tools = rows(.hosts)
        snapshot.seatSetup = rows(.seatDetail)
        snapshot.apps = rows(.appsAndWork)
        snapshot.operatorRows = rows(.operator)
        snapshot.seats = rows(.seats)
        snapshot.processes = rows(.appProcesses)
        if ordered.contains(where: { $0.context.source == .inventory }) {
            let inventory = Dictionary(grouping: ordered.flatMap(\.inventory), by: \.seatID)
            let seatIDs = Set(snapshot.seats.compactMap(\.seatID)).union(inventory.keys)
            snapshot.seatEvidence = seatIDs.sorted().map { id in
                SeatEvidenceSeat(id: id, name: id, host: "Server Inventory", checks: inventory[id]?.map(\.check) ?? [])
            }
        }

        if let listener = readings[SourceKey(source: .operatorStatus, partition: "")],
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
    enum Source: String, Hashable, Sendable {
        case status = "server-status"
        case operationsAudit = "server-ops-audit-tail"
        case resourceAudit = "resource-policy-audit-tail"
        case resources = "resource-status"
        case doctor = "doctor-report"
        case inventory = "server-seat-inventory"
        case lanes = "fleet-view-lanes"
        case operatorStatus = "eavesdropper-status"
        case allowlist = "ops-allowlist"

        var freshnessWindow: TimeInterval {
            switch self {
            case .operatorStatus: return 5 * 60
            // Published inventory follows the six-hour spool cadence. The Mac's
            // five-minute cache governs its direct, on-demand inventory reads.
            case .inventory: return 6 * 3_600
            case .status, .doctor, .lanes, .resources, .operationsAudit, .resourceAudit, .allowlist:
                return 45 * 60
            }
        }
    }

    struct SourceKey: Hashable, Sendable {
        let source: Source
        let partition: String
    }

    struct Context: Sendable {
        let source: Source
        let collected: Date

        var stamp: ObservationStamp {
            ObservationStamp(
                collectedAt: collected, validFor: source.freshnessWindow,
                generation: "\(source.rawValue):\(collected.timeIntervalSince1970)"
            )
        }

        func checkTime(_ raw: String) throws {
            guard parseTime(raw) == collected else { throw PublishedReadingError.invalidTimestamp }
        }

        func row(
            _ id: String, _ title: String, _ detail: String, _ state: ReadingState,
            evidence: [EvidenceField] = []
        ) -> ReadingRow {
            let publisher = source == .operatorStatus ? "Reported by the Operator" : "Reported by the server"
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
        var inventory: [Inventory.Record] = []
        var audit: [TimedAudit] = []
        var paused: Bool?
    }

    struct TimedAudit: Sendable {
        let time: Date
        let row: AuditRow
    }

    func serverCard(at now: Date) -> PlaceCard {
        let source = "Reported by the server"
        guard let report = readings[SourceKey(source: .status, partition: "")] else {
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
        case .operationsAudit, .resourceAudit:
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
                return context.row("server-tool-\(tool)", tool, label(state) ?? "Unknown",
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

        struct Record: Sendable {
            let seatID: String
            let check: SeatEvidenceCheck
        }

        func reading(_ context: Context) throws -> Reading {
            let name = platform.utf8
            guard contract == "muster-seat-inventory/1", (1...32).contains(name.count),
                  let first = name.first, (97...122).contains(first),
                  name.dropFirst().allSatisfy({ (97...122).contains($0) || (48...57).contains($0) || $0 == 45 })
            else { throw PublishedReadingError.unsupported }
            try context.checkTime(generatedAt)

            var rows: [ReadingRow] = []
            var records: [Record] = []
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
                    records.append(Record(seatID: id, check: check))
                }
                var row = seat.row(context, seatID: id, platform: platform)
                row.ruleID = check?.ruleID
                if rowIDs.insert(row.id).inserted { rows.append(row) }
            }
            return Reading(context: context, partition: platform, panels: [.seatDetail: rows], inventory: records)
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
                return context.row("server-lane-\(appKey)-\(slug)", app, slug,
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
                let id = "\(context.source.rawValue)-\(time)-\(identifier(jobId) ?? String(index))"
                return TimedAudit(time: date, row: AuditRow(id: id, title: verb, detail: detail, state: state,
                                                           when: formatTime(date)))
            }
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

private func parseTime(_ value: String) -> Date? {
    let text = value as NSString
    guard let parts = publishedTimePattern.firstMatch(in: value, range: NSRange(location: 0, length: text.length))
    else { return nil }

    let whole = text.substring(with: parts.range(at: 1)) + "Z"
    let formatter = ISO8601DateFormatter()
    // The round trip rejects impossible dates that Foundation may normalize.
    guard !whole.hasPrefix("0000-"), let local = formatter.date(from: whole), formatter.string(from: local) == whole
    else { return nil }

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
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US")
    formatter.timeZone = TimeZone(identifier: "America/Chicago")
    formatter.dateFormat = "MMM d, yyyy h:mm a"
    return formatter.string(from: date)
}

private func bytes(_ value: ReadingInteger?) -> String? {
    guard let value = value?.value else { return nil }
    return ByteCountFormatter.string(fromByteCount: value, countStyle: .memory)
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
