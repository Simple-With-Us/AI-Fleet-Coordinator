import Foundation
import MusterKit
import MusterRemote

// Muster on the Mac publishing its readings (design section 2, component 3).
//
// Two halves, kept apart on purpose:
//
//   * `MacReadingProjections` is a pure builder. Its inputs are the contents of the Mac report
//     files the design names and a clock; its outputs are schema-1 projections for `host ==
//     "mac"`. It opens no file, reads no key and touches no network, so it is testable from
//     fixture bytes alone.
//   * `MacReadingPublisher` seals and signs one projection, and `MacReadingUploader` puts the
//     sealed envelope on the hub. Both are thin, and neither exists while the bridge is off.
//
// Every projection is an allowlist: a field this file does not name is dropped, and a source
// without a projection is not published at all. A payload is admitted through MusterKit's own
// decoder (`PublishedReadings.ingest`) before it can leave the Mac, so a projection that the
// phone would refuse never reaches the hub. A missing or malformed report file gives no
// reading at all, never a crash and never an empty reading dressed up as a healthy one.

/// The Mac report files the design names (Where Every Reading Comes From), as the bridge read
/// them. A nil field is a file that was missing, unreadable or too large.
struct MacReportContents: Equatable {
    /// `~/.local/state/fleet-tools/mac-services.json`
    var macServices: Data?
    /// `~/.local/state/fleet-tools/app-processes.json`
    var appProcesses: Data?
    /// `~/.local/state/fleet-tools/vms/<label>.json`, keyed by the file's own stem.
    var virtualMachines: [String: Data] = [:]
    /// `~/.local/state/fleet-tools/bearer-status.json`
    var bearers: Data?
    /// `~/.local/state/fleet-tools/worker-health.json`
    var workerHealth: Data?
    /// `~/.local/state/fleet-tools/report.json`
    var doctor: Data?
    /// `~/.local/state/fleet-tools/ops-audit.jsonl`
    var opsAudit: Data?
    /// `~/.simple-tools/listener/knobs.jsonl`
    var knobsAudit: Data?
    /// `~/Library/Application Support/Muster/drift-history.json`
    var driftHistory: Data?
    /// `~/.local/state/fleet-knobs/lkg.json`
    var knobCopy: Data?

    init() {}
}

/// One schema-1 projection for `host == "mac"`, ready to be sealed.
struct MacProjection: Equatable {
    /// MusterKit's source name, which is the envelope's `source`.
    let source: String
    /// The payload bytes the phone's `PublishedReadings` reads.
    let payload: Data
    /// The payload's own `generatedAt`, as the envelope's `collectedAt`.
    let collectedAt: ReportTimestamp
}

/// Builds the Mac's projections from report file contents.
enum MacReadingProjections {

    /// Every source this builder can publish. A source the design lists for the Mac that is
    /// not here has no file behind it; see the gaps recorded in the lane's report.
    static let sources = [
        "mac-agents", "app-processes", "virtual-machines", "bearers", "worker-health",
        "doctor-report", "ops-audit-tail", "knobs-audit-tail", "drift-history", "controls",
    ]

    /// The newest audit rows one reading carries.
    static let auditTailLimit = 200

    /// Builds every projection the given contents support, in a stable order.
    static func build(from contents: MacReportContents, now: Date) -> [MacProjection] {
        var out: [MacProjection] = []
        if let projection = macAgents(contents.macServices, now: now) { out.append(projection) }
        if let projection = appProcesses(contents.appProcesses, now: now) { out.append(projection) }
        if let projection = virtualMachines(contents.virtualMachines, now: now) { out.append(projection) }
        if let projection = bearers(contents.bearers, now: now) { out.append(projection) }
        if let projection = workerHealth(contents.workerHealth, now: now) { out.append(projection) }
        if let projection = doctorReport(contents.doctor, now: now) { out.append(projection) }
        if let projection = opsAuditTail(contents.opsAudit, now: now) { out.append(projection) }
        if let projection = knobsAuditTail(contents.knobsAudit, now: now) { out.append(projection) }
        if let projection = driftHistory(contents.driftHistory, now: now) { out.append(projection) }
        if let projection = controls(contents.knobCopy, now: now) { out.append(projection) }
        return out
    }

    // MARK: - Admission

    /// Seals the payload only when MusterKit's own decoder accepts it for `host == "mac"`.
    ///
    /// This is the bridge's parity gate: the phone and the Mac read through the same
    /// `PublishedReadings`, so a payload that does not ingest here would never show on the
    /// phone either. A refused payload is dropped, never repaired.
    private static func projection(
        source: String, payload: CanonicalValue, collectedAt text: String, now: Date
    ) -> MacProjection? {
        guard let stamp = ReportTimestamp(text: text), let bytes = try? payload.canonicalBytes() else {
            return nil
        }
        var readings = PublishedReadings()
        let metadata = PublishedReadingMetadata(
            host: "mac", source: source, schema: 1,
            collectedAt: stamp.date, publishedAt: stamp.date)
        do {
            try readings.ingest(metadata, payload: Data(bytes), now: now)
        } catch {
            return nil
        }
        return MacProjection(source: source, payload: Data(bytes), collectedAt: stamp)
    }

    /// A whole-second `muster-reading/1` time for the file's own stamp.
    ///
    /// A report time in the future is clamped to now, because a reading may not claim to have
    /// been collected after it was published. Microseconds are dropped so the Mac and the
    /// phone parse the same instant from the same text.
    private static func stampText(_ text: String?, now: Date) -> String? {
        guard let text, let parsed = ReportTimestamp(text: text) else { return nil }
        let nowSeconds = Int64(now.timeIntervalSince1970.rounded(.down))
        return SpecTime.format(min(parsed.epochMicroseconds / 1_000_000, nowSeconds))
    }

    private static func nowText(_ now: Date) -> String {
        SpecTime.format(Int64(now.timeIntervalSince1970.rounded(.down)))
    }

    // MARK: - Field rules

    /// MusterKit's own rules for the two string shapes a projection may carry, checked before
    /// anything is written. A value that fails is omitted, so one odd field never costs a
    /// whole reading: MusterKit's decoder refuses an entire reading for one bad row.
    private enum Field {
        static let identifierSet = CharacterSet(
            charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.@")
        static let labelSet = CharacterSet(
            charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 -_.@():+[]?")

        /// 1 to 140 bytes of letters, digits, `-`, `_`, `.` and `@`; never `.` or `..`.
        static func identifier(_ value: String?) -> String? {
            guard let value, (1...140).contains(value.utf8.count), value != ".", value != ".." else {
                return nil
            }
            return value.unicodeScalars.allSatisfy(identifierSet.contains) ? value : nil
        }

        /// 1 to 140 bytes of the identifier set plus space, `()`, `:`, `+`, `[]` and `?`.
        static func label(_ value: String?) -> String? {
            guard let value, (1...140).contains(value.utf8.count) else { return nil }
            return value.unicodeScalars.allSatisfy(labelSet.contains) ? value : nil
        }
    }

    /// A non-negative integer the phone's canonical reader accepts.
    private static func count(_ value: Int?) -> CanonicalValue? {
        guard let value, value >= 0, Int64(value) <= canonicalMaximumInteger else { return nil }
        return .int(Int64(value))
    }

    // MARK: - mac-agents (`~/.local/state/fleet-tools/mac-services.json`)

    private struct MacServicesFile: Decodable {
        let schemaVersion: Int
        let tool: String
        let generatedAt: String?
        let agents: [Agent]?

        struct Agent: Decodable {
            let label: String?
            let installed: Bool?
            let loaded: Bool?
            let pid: Int?
            let lastExitStatus: Int?
            let error: String?
        }
    }

    /// The Mac's LaunchAgents, as the collector's file holds them.
    ///
    /// The collector's own rule is kept: an agent whose lifecycle fields could not be read is
    /// not observed, so it publishes no `installed` or `drifted` flag and reads as unknown,
    /// never as a pass.
    static func macAgents(_ data: Data?, now: Date) -> MacProjection? {
        guard let data, let file = try? JSONDecoder().decode(MacServicesFile.self, from: data),
              file.schemaVersion == 1, file.tool == "fleet-mac-services",
              let stamp = stampText(file.generatedAt, now: now) else { return nil }
        let rows: [CanonicalValue] = (file.agents ?? []).compactMap { agent in
            guard let label = Field.identifier(agent.label) else { return nil }
            let observed = agent.error == nil && agent.installed != nil && agent.loaded != nil
            let loaded = agent.loaded == true
            let running = observed && loaded && (agent.pid ?? 0) > 0
            let lastRunFailed = observed && loaded && !running && (agent.lastExitStatus ?? 0) != 0
            let drifted = observed && ((agent.installed == true && !loaded) || lastRunFailed)
            let state: String
            if !observed {
                state = "unknown"
            } else if loaded {
                state = running ? "running" : "loaded"
            } else {
                state = "unloaded"
            }
            var members: [CanonicalMember] = [
                .init(key: "label", value: .string(label)),
                .init(key: "state", value: .string(state)),
            ]
            if let installed = agent.installed {
                members.append(.init(key: "installed", value: .bool(installed)))
            }
            if observed {
                members.append(.init(key: "drifted", value: .bool(drifted)))
            }
            if let exit = agent.lastExitStatus, let value = count(exit) {
                members.append(.init(key: "lastExitCode", value: value))
            }
            return .object(members)
        }
        let payload = CanonicalValue.object([
            .init(key: "schemaVersion", value: .int(1)),
            .init(key: "generatedAt", value: .string(stamp)),
            .init(key: "agents", value: .array(Array(rows.prefix(1_024)))),
        ])
        return projection(source: "mac-agents", payload: payload, collectedAt: stamp, now: now)
    }

    // MARK: - app-processes (`~/.local/state/fleet-tools/app-processes.json`)

    private struct AppProcessesFile: Decodable {
        let schemaVersion: Int
        let tool: String
        let generatedAt: String?
        let hosts: [Host]?

        struct Host: Decodable {
            let host: String?
            let processes: [Row]?
        }

        struct Row: Decodable {
            let pid: Int?
            let executable: String?
            let launchdLabel: String?
            let pm2Name: String?
            let systemdUnit: String?
            let state: String?
            let matchedBy: String?
        }
    }

    /// The Mac's own half of the process census.
    ///
    /// Only the host document the collector filed under `mac` is published: the server's half
    /// belongs to the server's own reading, and a Mac reading never carries another host's
    /// processes.
    static func appProcesses(_ data: Data?, now: Date) -> MacProjection? {
        guard let data, let file = try? JSONDecoder().decode(AppProcessesFile.self, from: data),
              file.schemaVersion == 1, file.tool == "fleet-app-processes",
              let stamp = stampText(file.generatedAt, now: now) else { return nil }
        let host = (file.hosts ?? []).first { $0.host == "mac" }
        let rows: [CanonicalValue] = (host?.processes ?? []).compactMap { row in
            guard let executable = Field.identifier(row.executable) else { return nil }
            var members: [CanonicalMember] = [.init(key: "executable", value: .string(executable))]
            if let pid = row.pid, let value = count(pid) {
                members.append(.init(key: "pid", value: value))
            }
            if let basis = Field.label(row.matchedBy) {
                members.append(.init(key: "matchBasis", value: .string(basis)))
            }
            if let owner = Field.label(row.launchdLabel ?? row.pm2Name ?? row.systemdUnit) {
                members.append(.init(key: "ownerService", value: .string(owner)))
            }
            if let state = processState(row.state) {
                members.append(.init(key: "state", value: .string(state)))
            }
            return .object(members)
        }
        let payload = CanonicalValue.object([
            .init(key: "schemaVersion", value: .int(1)),
            .init(key: "generatedAt", value: .string(stamp)),
            .init(key: "processes", value: .array(Array(rows.prefix(1_024)))),
        ])
        return projection(source: "app-processes", payload: payload, collectedAt: stamp, now: now)
    }

    /// The collector's process word in MusterKit's own vocabulary. A word MusterKit does not
    /// know is left out, so the row reads as unknown rather than failing the whole reading.
    private static func processState(_ raw: String?) -> String? {
        switch raw {
        case "running": return "running"
        case "sleeping", "idle", "waiting": return "ok"
        case "stopped": return "stopped"
        case "zombie", "dead": return "failed"
        default: return nil
        }
    }

    // MARK: - virtual-machines (`~/.local/state/fleet-tools/vms/<label>.json`)

    private struct VmFile: Decodable {
        let schemaVersion: Int?
        let tool: String?
        let generatedAt: String?
        let hostLabel: String?
        let uptimeSec: Int?
        let load1: Double?
        let cpuCount: Int?
        let disks: [Disk]?

        struct Disk: Decodable {
            let mount: String?
            let totalBytes: Double?
            let freeBytes: Double?
        }
    }

    /// Every VM report the doctor pulled to this Mac.
    ///
    /// One reading carries one `generatedAt`, so it takes the oldest report's own time: no VM
    /// is shown as fresher than its own file. A report the collector wrote proves only that the
    /// VM answered, so its row says `running`; a report with no measurement at all says
    /// nothing and reads as unknown.
    static func virtualMachines(_ files: [String: Data], now: Date) -> MacProjection? {
        guard !files.isEmpty else { return nil }
        var readings: [(stem: String, report: VmFile, stamp: String)] = []
        for stem in files.keys.sorted() {
            guard let data = files[stem],
                  let report = try? JSONDecoder().decode(VmFile.self, from: data),
                  report.schemaVersion == 1, report.tool == "fleet-vm-status",
                  let stamp = stampText(report.generatedAt, now: now) else { continue }
            readings.append((stem, report, stamp))
        }
        guard let oldest = readings.map(\.stamp).min() else { return nil }
        let rows: [CanonicalValue] = readings.compactMap { entry in
            guard let id = Field.identifier(entry.stem) else { return nil }
            let name = Field.label(entry.report.hostLabel) ?? Field.label(entry.stem) ?? id
            var members: [CanonicalMember] = [
                .init(key: "id", value: .string(id)),
                .init(key: "name", value: .string(name)),
            ]
            let measured = entry.report.uptimeSec != nil || entry.report.load1 != nil
                || entry.report.cpuCount != nil || !(entry.report.disks ?? []).isEmpty
            if measured {
                members.append(.init(key: "state", value: .string("running")))
            }
            return .object(members)
        }
        let payload = CanonicalValue.object([
            .init(key: "schemaVersion", value: .int(1)),
            .init(key: "generatedAt", value: .string(oldest)),
            .init(key: "machines", value: .array(Array(rows.prefix(1_024)))),
        ])
        return projection(source: "virtual-machines", payload: payload, collectedAt: oldest, now: now)
    }

    // MARK: - bearers (`~/.local/state/fleet-tools/bearer-status.json`)

    private struct BearersFile: Decodable {
        let schemaVersion: Int
        let generatedAt: String?
        let rows: [Row]?

        struct Row: Decodable {
            let identity: String?
            let kind: String?
            let active: Bool?
            let expiresAt: String?
            let missingRecords: [String]?
        }
    }

    /// The bearers' metadata: identity, kind, whether it is live, when it expires and which
    /// records it is missing. A bearer value is never in this file and never in a reading.
    static func bearers(_ data: Data?, now: Date) -> MacProjection? {
        guard let data, let file = try? JSONDecoder().decode(BearersFile.self, from: data),
              file.schemaVersion == 1,
              let stamp = stampText(file.generatedAt, now: now) else { return nil }
        let rows: [CanonicalValue] = (file.rows ?? []).compactMap { row in
            guard let identity = Field.identifier(row.identity) else { return nil }
            var members: [CanonicalMember] = [.init(key: "identity", value: .string(identity))]
            if let kind = Field.label(row.kind) {
                members.append(.init(key: "kind", value: .string(kind)))
            }
            if let active = row.active {
                members.append(.init(key: "active", value: .bool(active)))
            }
            if let expiresAt = row.expiresAt, SpecTime(text: expiresAt) != nil {
                members.append(.init(key: "expiresAt", value: .string(expiresAt)))
            }
            let missing = (row.missingRecords ?? []).compactMap { Field.label($0) }
            if !missing.isEmpty {
                members.append(.init(
                    key: "missingRecords", value: .array(missing.map { .string($0) })))
            }
            return .object(members)
        }
        let payload = CanonicalValue.object([
            .init(key: "schemaVersion", value: .int(1)),
            .init(key: "generatedAt", value: .string(stamp)),
            .init(key: "bearers", value: .array(Array(rows.prefix(1_024)))),
        ])
        return projection(source: "bearers", payload: payload, collectedAt: stamp, now: now)
    }

    // MARK: - worker-health (`~/.local/state/fleet-tools/worker-health.json`)

    private struct WorkerHealthFile: Decodable {
        let schemaVersion: Int
        let tool: String
        let generatedAt: String?
        let seats: [Seat]?

        struct Seat: Decodable {
            let seat: String?
            let state: String?
            let note: String?
        }
    }

    /// The Worker's seat health.
    ///
    /// MusterKit's `worker-health` vocabulary has no word for the Worker's `warn`, so a
    /// warning seat publishes `unknown` with the Worker's own word in its detail rather than
    /// being dressed up as a failure. The gap is recorded in the lane's report.
    static func workerHealth(_ data: Data?, now: Date) -> MacProjection? {
        guard let data, let file = try? JSONDecoder().decode(WorkerHealthFile.self, from: data),
              file.schemaVersion == 1, file.tool == "fleet-worker-health",
              let stamp = stampText(file.generatedAt, now: now) else { return nil }
        let rows: [CanonicalValue] = (file.seats ?? []).compactMap { seat in
            guard let name = Field.identifier(seat.seat) else { return nil }
            var members: [CanonicalMember] = [.init(key: "name", value: .string(name))]
            let state: String
            var detail = seat.note
            switch seat.state {
            case "ok": state = "ok"
            case "fail": state = "failed"
            case "warn":
                state = "unknown"
                detail = detail.map { "\($0) (warn)" } ?? "Worker reports warn"
            default: state = "unknown"
            }
            members.append(.init(key: "state", value: .string(state)))
            if let text = Field.label(detail) {
                members.append(.init(key: "detail", value: .string(text)))
            }
            return .object(members)
        }
        let payload = CanonicalValue.object([
            .init(key: "schemaVersion", value: .int(1)),
            .init(key: "generatedAt", value: .string(stamp)),
            .init(key: "workers", value: .array(Array(rows.prefix(1_024)))),
        ])
        return projection(source: "worker-health", payload: payload, collectedAt: stamp, now: now)
    }

    // MARK: - doctor-report (`~/.local/state/fleet-tools/report.json`)

    private struct DoctorFile: Decodable {
        let schemaVersion: Int
        let tool: String
        let generatedAt: String?
        let hosts: [Host]?

        struct Host: Decodable {
            let host: String?
            let generatedAt: String?
            let reachable: Bool?
            let checks: [Check]?
        }

        struct Check: Decodable {
            let tool: String?
            let state: String?
            let version: String?
            let basis: String?
        }
    }

    /// This Mac's half of the doctor's report: one row per tool, with its state, version and
    /// the basis the doctor gave. No path is carried: the doctor's `path` field is not part of
    /// this projection at all.
    static func doctorReport(_ data: Data?, now: Date) -> MacProjection? {
        guard let data, let file = try? JSONDecoder().decode(DoctorFile.self, from: data),
              file.schemaVersion == 1, file.tool == "fleet-tools-doctor" else { return nil }
        let host = (file.hosts ?? []).first { $0.host == "mac" }
        guard let host, let stamp = stampText(host.generatedAt ?? file.generatedAt, now: now) else {
            return nil
        }
        let rows: [CanonicalValue] = (host.checks ?? []).compactMap { check in
            guard let tool = Field.identifier(check.tool) else { return nil }
            var members: [CanonicalMember] = [.init(key: "tool", value: .string(tool))]
            if let state = Field.identifier(check.state) {
                members.append(.init(key: "state", value: .string(state)))
            }
            if let version = Field.label(check.version) {
                members.append(.init(key: "version", value: .string(version)))
            }
            if let basis = Field.label(check.basis) {
                members.append(.init(key: "basis", value: .string(basis)))
            }
            return .object(members)
        }
        let payload = CanonicalValue.object([
            .init(key: "generatedAt", value: .string(stamp)),
            .init(key: "tools", value: .array(Array(rows.prefix(1_024)))),
        ])
        return projection(source: "doctor-report", payload: payload, collectedAt: stamp, now: now)
    }

    // MARK: - ops-audit-tail (`~/.local/state/fleet-tools/ops-audit.jsonl`)

    /// The one field both audit files share.
    private protocol AuditRowSource: Decodable {
        var time: String? { get }
    }

    private struct OpsAuditRow: Decodable, AuditRowSource {
        let time: String?
        let verb: String?
        let target: String?
        let result: String?
        let via: String?
    }

    /// The Mac's own operations audit: time, verb, target name, result and `via`. What a
    /// command printed is not in the file and never in a reading.
    static func opsAuditTail(_ data: Data?, now: Date) -> MacProjection? {
        guard let data else { return nil }
        let rows = auditRows(
            data, now: now,
            verb: { (row: OpsAuditRow) in row.verb }
        ) { (row: OpsAuditRow) -> [CanonicalMember] in
            var members: [CanonicalMember] = []
            if let target = Field.label(row.target) {
                members.append(.init(key: "target", value: .string(target)))
            }
            if let result = Field.label(row.result) {
                members.append(.init(key: "result", value: .string(result)))
            }
            if let via = Field.identifier(row.via) {
                members.append(.init(key: "via", value: .string(via)))
            }
            return members
        }
        let payload = CanonicalValue.object([.init(key: "rows", value: .array(rows))])
        return projection(source: "ops-audit-tail", payload: payload, collectedAt: nowText(now), now: now)
    }

    // MARK: - knobs-audit-tail (`~/.simple-tools/listener/knobs.jsonl`)

    private struct KnobsAuditRow: Decodable, AuditRowSource {
        let time: String?
        let seat: String?
        let key: String?
        let new: String?
        let result: String?
    }

    /// The knob writer's audit: time, seat, key and result.
    ///
    /// The file's `old` and `new` values are never published, even for a non-secret knob: a
    /// reading carries no knob value. The verb is `set` when the row wrote a value and `unset`
    /// when it cleared one, because the writer records no verb of its own.
    static func knobsAuditTail(_ data: Data?, now: Date) -> MacProjection? {
        guard let data else { return nil }
        let rows = auditRows(
            data, now: now,
            verb: { (row: KnobsAuditRow) in row.new == nil ? "unset" : "set" }
        ) { (row: KnobsAuditRow) -> [CanonicalMember] in
            var members: [CanonicalMember] = []
            if let target = Field.identifier(row.key) {
                members.append(.init(key: "target", value: .string(target)))
            }
            if let result = Field.label(row.result) {
                members.append(.init(key: "result", value: .string(result)))
            }
            if let via = Field.identifier(row.seat) {
                members.append(.init(key: "via", value: .string(via)))
            }
            return members
        }
        let payload = CanonicalValue.object([.init(key: "rows", value: .array(rows))])
        return projection(source: "knobs-audit-tail", payload: payload, collectedAt: nowText(now), now: now)
    }

    /// Reads one JSON object a line, keeps the newest rows whose time the phone can parse and
    /// that are not in the future, and lets the caller add the fields its source carries. A
    /// row without a verb the phone can read is left out.
    private static func auditRows<Row: AuditRowSource>(
        _ data: Data, now: Date,
        verb: (Row) -> String?,
        members: (Row) -> [CanonicalMember]
    ) -> [CanonicalValue] {
        guard let text = String(data: data, encoding: .utf8) else { return [] }
        let nowSeconds = Int64(now.timeIntervalSince1970.rounded(.down))
        let decoder = JSONDecoder()
        var kept: [(seconds: Int64, value: CanonicalValue)] = []
        for line in text.split(separator: "\n", omittingEmptySubsequences: true) {
            guard let row = try? decoder.decode(Row.self, from: Data(line.utf8)),
                  let time = row.time.flatMap({ ReportTimestamp(text: $0) }),
                  let verbText = Field.label(verb(row)) else { continue }
            let seconds = time.epochMicroseconds / 1_000_000
            guard seconds <= nowSeconds else { continue }
            var rowMembers = members(row)
            rowMembers.append(.init(key: "verb", value: .string(verbText)))
            rowMembers.append(.init(key: "time", value: .string(SpecTime.format(seconds))))
            kept.append((seconds, .object(rowMembers)))
        }
        let newest = kept.sorted { $0.seconds > $1.seconds }.prefix(auditTailLimit)
        return newest.map(\.value)
    }

    // MARK: - drift-history (`~/Library/Application Support/Muster/drift-history.json`)

    private struct DriftHistoryFile: Decodable {
        let schemaVersion: Int
        let transitions: [Transition]?

        struct Transition: Decodable {
            let id: String?
            let at: Date
            let seat: String
            let kind: String
            let ruleID: String?
            let fromState: String?
            let toState: String
        }
    }

    /// The drift history the app keeps on disk.
    ///
    /// The payload's `generatedAt` is the newest transition, so no turn is ever shown as
    /// newer than the reading that carries it. A turn whose words MusterKit does not know is
    /// left out rather than failing the whole history.
    static func driftHistory(_ data: Data?, now: Date) -> MacProjection? {
        guard let data else { return nil }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        guard let file = try? decoder.decode(DriftHistoryFile.self, from: data),
              file.schemaVersion == 1 else { return nil }
        let nowSeconds = Int64(now.timeIntervalSince1970.rounded(.down))
        let turns = (file.transitions ?? []).compactMap { turn -> (Int64, CanonicalValue)? in
            let seconds = Int64(turn.at.timeIntervalSince1970.rounded(.down))
            guard seconds <= nowSeconds,
                  let seat = Field.identifier(turn.seat),
                  let toState = Field.identifier(turn.toState),
                  driftStates.contains(toState),
                  SeatEvidenceKind(rawValue: turn.kind) != nil else { return nil }
            var members: [CanonicalMember] = [
                .init(key: "seat", value: .string(seat)),
                .init(key: "toState", value: .string(toState)),
                .init(key: "kind", value: .string(turn.kind)),
                .init(key: "at", value: .string(SpecTime.format(seconds))),
            ]
            if let id = Field.identifier(turn.id) {
                members.append(.init(key: "id", value: .string(id)))
            }
            if let rule = Field.identifier(turn.ruleID) {
                members.append(.init(key: "ruleId", value: .string(rule)))
            }
            if let from = Field.identifier(turn.fromState) {
                members.append(.init(key: "fromState", value: .string(from)))
            }
            return (seconds, .object(members))
        }
        let newest = turns.map(\.0).max() ?? nowSeconds
        let payload = CanonicalValue.object([
            .init(key: "schemaVersion", value: .int(1)),
            .init(key: "generatedAt", value: .string(SpecTime.format(newest))),
            .init(key: "turns", value: .array(Array(turns.sorted { $0.0 > $1.0 }
                .prefix(500).map(\.1)))),
        ])
        return projection(
            source: "drift-history", payload: payload,
            collectedAt: SpecTime.format(newest), now: now)
    }

    /// The states MusterKit's drift rows know.
    private static let driftStates: Set<String> = [
        "passed", "covered", "drift", "missing", "unproven", "unsupported", "unknown",
    ]

    // MARK: - controls (`~/.local/state/fleet-knobs/lkg.json`)

    private struct KnobCopyFile: Decodable {
        let schema: Int
        let savedEpoch: Double?
        let savedAt: String?
        let knobs: [String: String]?

        enum CodingKeys: String, CodingKey {
            case schema
            case savedEpoch = "saved_epoch"
            case savedAt = "saved_at"
            case knobs
        }
    }

    /// The last-known-good copy of the non-secret knobs.
    ///
    /// The engine writes only registered non-secret knobs here and refuses to write a secret
    /// value into the file, so a value in this copy is publishable. Every row says
    /// `isSecretNameOnly: false` for the same reason; a value the phone's label rule refuses
    /// is dropped and the row keeps its state.
    static func controls(_ data: Data?, now: Date) -> MacProjection? {
        guard let data, let file = try? JSONDecoder().decode(KnobCopyFile.self, from: data),
              file.schema == 1, let knobs = file.knobs else { return nil }
        let nowSeconds = Int64(now.timeIntervalSince1970.rounded(.down))
        let savedSeconds: Int64
        if let epoch = file.savedEpoch {
            savedSeconds = Int64(epoch.rounded(.down))
        } else if let stamp = stampText(file.savedAt, now: now),
                  let parsed = SpecTime(text: stamp) {
            savedSeconds = parsed.secondsSinceEpoch
        } else {
            return nil
        }
        let clamped = min(savedSeconds, nowSeconds)
        let age = nowSeconds - clamped
        let state = age <= knobCopyMaximumAge ? "current" : "stale"
        let rows: [CanonicalValue] = knobs.keys.sorted().compactMap { name in
            guard let key = Field.identifier(name) else { return nil }
            var members: [CanonicalMember] = [
                .init(key: "key", value: .string(key)),
                .init(key: "state", value: .string(state)),
                .init(key: "isSecretNameOnly", value: .bool(false)),
            ]
            if let value = Field.label(knobs[name]) {
                members.append(.init(key: "value", value: .string(value)))
            }
            if let seconds = count(Int(age)) {
                members.append(.init(key: "ageSeconds", value: seconds))
            }
            return .object(members)
        }
        let payload = CanonicalValue.object([
            .init(key: "schemaVersion", value: .int(1)),
            .init(key: "generatedAt", value: .string(SpecTime.format(clamped))),
            .init(key: "items", value: .array(Array(rows.prefix(1_024)))),
        ])
        return projection(
            source: "controls", payload: payload,
            collectedAt: SpecTime.format(clamped), now: now)
    }

    /// The engine's own window: a copy older than this is ignored by every reader.
    private static let knobCopyMaximumAge: Int64 = 48 * 3_600
}

/// Reads the Mac report files the design names. A file that is missing, is not a regular
/// file, or is larger than the cap is simply not there.
struct MacReportReader {
    /// The largest file the bridge will load whole.
    static let maximumFileBytes = 4 * 1_024 * 1_024

    let home: URL

    init(home: URL = FileManager.default.homeDirectoryForCurrentUser) {
        self.home = home
    }

    func read() -> MacReportContents {
        var contents = MacReportContents()
        contents.macServices = file(".local/state/fleet-tools/mac-services.json")
        contents.appProcesses = file(".local/state/fleet-tools/app-processes.json")
        contents.virtualMachines = directory(".local/state/fleet-tools/vms")
        contents.bearers = file(".local/state/fleet-tools/bearer-status.json")
        contents.workerHealth = file(".local/state/fleet-tools/worker-health.json")
        contents.doctor = file(".local/state/fleet-tools/report.json")
        contents.opsAudit = file(".local/state/fleet-tools/ops-audit.jsonl")
        contents.knobsAudit = file(".simple-tools/listener/knobs.jsonl")
        contents.driftHistory = file("Library/Application Support/Muster/drift-history.json")
        contents.knobCopy = file(".local/state/fleet-knobs/lkg.json")
        return contents
    }

    private func file(_ relative: String) -> Data? {
        let url = home.appendingPathComponent(relative)
        guard let values = try? url.resourceValues(
                forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey]),
              values.isRegularFile == true, values.isSymbolicLink != true,
              let size = values.fileSize, size <= Self.maximumFileBytes,
              let data = try? Data(contentsOf: url) else { return nil }
        return data
    }

    private func directory(_ relative: String) -> [String: Data] {
        let url = home.appendingPathComponent(relative, isDirectory: true)
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: url.path) else {
            return [:]
        }
        var out: [String: Data] = [:]
        for name in names.sorted() where name.hasSuffix(".json") {
            let stem = String(name.dropLast(5))
            if let data = file("\(relative)/\(name)") { out[stem] = data }
        }
        return out
    }
}

/// What the bridge can fail with once it is on.
enum MacBridgeError: Error, Equatable {
    case noHubURL
    case missingBearerToken
    case badHubURL
    case hubRefused(statusCode: Int)
}

/// Seals and signs one projection to every device on the applied trust list.
struct MacReadingPublisher {
    /// The applied trust list: its version is the envelope's, and its devices are the
    /// recipients.
    let trustList: SignedTrustList
    /// The Mac publisher's own signing key.
    let signingKey: P256SigningKey

    /// The signed, sealed `muster-reading/1` envelope for one projection.
    func envelope(for projection: MacProjection, publishedAt: ReportTimestamp) throws -> ReadingEnvelope {
        try ReadingEnvelope.seal(
            host: .mac,
            source: projection.source,
            schema: 1,
            collectedAt: projection.collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustList.body.version,
            recipients: trustList.body.devices.map {
                (deviceId: $0.deviceId, readingKey: $0.readingKey)
            },
            plaintext: Array(projection.payload),
            signingKey: signingKey)
    }
}

/// Puts sealed envelopes on the hub.
///
/// `HubWireClient` has no verb for `POST /v1/envelopes?to=<device-id>`, so this posts through
/// MusterRemote's own `HubHTTPTransport` and the same hub route the server publisher uses. The
/// hub sees base64 of an envelope it never parses.
struct MacReadingUploader {
    let baseURL: URL
    let transport: any HubHTTPTransport
    let bearerTokenProvider: @Sendable () -> String?

    func upload(_ envelope: ReadingEnvelope) async throws {
        guard let token = bearerTokenProvider()?.trimmingCharacters(in: .whitespacesAndNewlines),
              !token.isEmpty else {
            throw MacBridgeError.missingBearerToken
        }
        let body = Data(try envelope.encodedBytes()).base64EncodedData()
        for deviceId in envelope.recipients {
            guard var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
                throw MacBridgeError.badHubURL
            }
            let prefix = components.path.hasSuffix("/")
                ? String(components.path.dropLast()) : components.path
            components.path = prefix + "/v1/envelopes"
            components.queryItems = [URLQueryItem(name: "to", value: deviceId)]
            guard let url = components.url else { throw MacBridgeError.badHubURL }
            let response = try await transport.send(HubHTTPRequest(
                method: "POST", url: url,
                headers: [
                    "Authorization": "Bearer \(token)",
                    "Content-Type": "text/plain",
                ],
                body: body))
            guard response.statusCode == 200 else {
                throw MacBridgeError.hubRefused(statusCode: response.statusCode)
            }
        }
    }
}

/// The bridge's composition root, default-off.
///
/// With the flag off `publish` returns before it reads a key, builds a transport or touches
/// the hub: the injected providers are never called, which is what the tests assert.
struct MacBridge {
    let store: BridgeSettingsStore
    let readReports: () -> MacReportContents
    let loadSigningKey: () throws -> P256SigningKey
    let loadTrustList: () throws -> SignedTrustList
    let makeTransport: (URL) throws -> any HubHTTPTransport
    let bearerToken: @Sendable () -> String?

    /// Publishes every reading the Mac's files give, and returns how many envelopes went out.
    @discardableResult
    func publish(now: Date) async throws -> Int {
        let settings = store.load()
        guard settings.isEnabled else { return 0 }
        guard let hubURL = settings.hubURL else { throw MacBridgeError.noHubURL }
        let projections = MacReadingProjections.build(from: readReports(), now: now)
        guard !projections.isEmpty else { return 0 }
        let trustList = try loadTrustList()
        // A closed list, or one with no device on it, has nobody to seal a reading to: the
        // phone is read-only then, so the bridge publishes nothing rather than failing.
        guard !trustList.body.devices.isEmpty else { return 0 }
        let publisher = MacReadingPublisher(trustList: trustList, signingKey: try loadSigningKey())
        let uploader = MacReadingUploader(
            baseURL: hubURL, transport: try makeTransport(hubURL),
            bearerTokenProvider: bearerToken)
        guard let publishedAt = ReportTimestamp(
            text: SpecTime.format(Int64(now.timeIntervalSince1970.rounded(.down)))) else {
            return 0
        }
        var sent = 0
        for projection in projections {
            try await uploader.upload(try publisher.envelope(for: projection, publishedAt: publishedAt))
            sent += 1
        }
        var updated = settings
        updated.lastPublishAt = now
        store.save(updated)
        return sent
    }
}
