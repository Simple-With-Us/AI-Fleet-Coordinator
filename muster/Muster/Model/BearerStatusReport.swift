import Combine
import Foundation

/// The bearer status the Mac's poll writes, and what Muster can say about it.
///
/// `~/.local/state/fleet-tools/bearer-status.json` is written every five minutes by
/// `com.jay.fleet-bearer-status` (`scripts/fleet-bearer-status.py`), which reads the Worker's
/// owner status API with the owner's own Cloudflare Access login.  It holds names, kinds,
/// times and counts, never a bearer.  A file that is missing, unreadable, of another version
/// or older than fifteen minutes reads as not known, never as a pass.
struct BearerStatusRow: Identifiable, Equatable {
    var id: String { identity }
    let identity: String
    let kind: String?
    let problem: String?
    let active: Bool?
    let expired: Bool?
    let expiresAt: String?
    let mcpAccept: Bool?
    let paused: Bool?
    let missingRecords: [String]
    let mismatchCount: Int?

    /// The row's word:  a bearer in good standing says so, anything else says what the Worker said.
    var verdict: String {
        if let problem, problem != "ok" { return problem.replacingOccurrences(of: "_", with: " ") }
        guard hasObservedStatus else { return "not known" }
        if expired == true { return "expired" }
        if active == false { return "no live bearer" }
        return "live"
    }

    var hasObservedStatus: Bool {
        active != nil && expired != nil && !(active == true && expired == true) && problem != "status_unavailable"
    }

    var isLive: Bool { hasObservedStatus && active == true && expired == false }

    var isHealthy: Bool { (problem == nil || problem == "ok") && isLive }

    func allows(_ action: BearerAction) -> Bool {
        guard hasObservedStatus else { return false }
        switch action {
        case .mint: return !isLive && missingRecords.isEmpty
        case .rotate: return isLive && missingRecords.isEmpty
        case .revoke: return isLive
        }
    }

    func matchesControlState(of other: Self) -> Bool {
        identity == other.identity && kind == other.kind && problem == other.problem &&
        active == other.active && expired == other.expired && expiresAt == other.expiresAt &&
        mcpAccept == other.mcpAccept && paused == other.paused &&
        Set(missingRecords) == Set(other.missingRecords)
    }

}

struct BearerStatusAlarm: Identifiable, Equatable {
    var id: String { key }
    let key: String
    let summary: String
    let since: String?
}

/// One hosted seat's tools as the Worker's seat-tools readiness API reported them (ok, missing,
/// unavailable, not_applicable).  The poll copies it next to the bearer rows;  names and states only.
struct SeatToolsRow: Identifiable, Equatable {
    var id: String { seat }
    let seat: String
    let problem: String?
    let tools: [SeatToolState]

    var isHealthy: Bool { tools.allSatisfy { $0.state == "ok" || $0.state == "not_applicable" } }
}

struct SeatToolState: Identifiable, Equatable {
    var id: String { tool }
    let tool: String
    let state: String
}

/// A known gap the poll lists but does not alarm on, until its owner decision lands.
struct SeatToolFinding: Identifiable, Equatable {
    var id: String { seat + "|" + tool }
    let seat: String
    let tool: String
    let state: String
}

enum SeatToolsOrder {
    static let tools = ["zulip", "linear", "wake", "fleetlink", "recall", "relay", "notes"]

    /// The Worker's tool order, then any tool the Worker added later by name.
    static func sorted(_ states: [String: String]) -> [SeatToolState] {
        let known = tools.compactMap { name in states[name].map { SeatToolState(tool: name, state: $0) } }
        let extra = states.keys.filter { !tools.contains($0) }.sorted().map { SeatToolState(tool: $0, state: states[$0] ?? "unknown") }
        return known + extra
    }
}

struct BearerStatusReading: Equatable {
    var rows: [BearerStatusRow] = []
    var seatTools: [SeatToolsRow] = []
    var findings: [SeatToolFinding] = []
    /// Why the poll could not read the seat tools this time, when it could not.
    var seatToolsError: String?
    var alarms: [BearerStatusAlarm] = []
    var generatedAt: Date?
    /// Whether the poll reached the Worker on its last run.
    var pollOk = false
    /// What the poll said went wrong, or why this file could not be read.
    var problem: String?
    var isCurrent = false

    var canConfirmAction: Bool { isCurrent && pollOk && problem == nil && generatedAt != nil }

    func matchesConfirmation(for action: BearerAction, captured: BearerStatusRow, observedAt: Date) -> Bool {
        guard canConfirmAction, let generatedAt, generatedAt >= observedAt else { return false }
        let matching = rows.filter { $0.identity == captured.identity }
        guard matching.count == 1, let row = matching.first else { return false }
        return row.allows(action) && row.matchesControlState(of: captured)
    }

}

enum BearerStatusContract {
    static let schemaVersion = 1
    static let maxAgeSeconds = 15 * 60
    static let fileName = "bearer-status.json"

    static func fileURL(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> URL {
        home.appendingPathComponent(".local", isDirectory: true)
            .appendingPathComponent("state", isDirectory: true)
            .appendingPathComponent("fleet-tools", isDirectory: true)
            .appendingPathComponent(fileName)
    }
}

enum BearerStatusReader {
    static func read(at url: URL = BearerStatusContract.fileURL(), now: Date = Date()) -> BearerStatusReading {
        guard FileManager.default.fileExists(atPath: url.path) else {
            return BearerStatusReading(problem: "No bearer status file at \(url.path).  The poll com.jay.fleet-bearer-status has not written one.")
        }
        guard let data = try? Data(contentsOf: url) else {
            return BearerStatusReading(problem: "The bearer status file could not be read.")
        }
        return parse(data, now: now)
    }

    static func parse(_ data: Data, now: Date) -> BearerStatusReading {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            return BearerStatusReading(problem: "The bearer status file is not valid JSON.")
        }
        guard (object["schemaVersion"] as? Int) == BearerStatusContract.schemaVersion else {
            return BearerStatusReading(problem: "The bearer status file is of another version, so it is not read.")
        }
        var reading = BearerStatusReading()
        reading.pollOk = jsonBool(object["ok"]) ?? false
        if let text = object["generatedAt"] as? String { reading.generatedAt = FleetTime.parse(text) }
        if let error = object["error"] as? String { reading.problem = error.replacingOccurrences(of: "_", with: " ") }
        let records = object["rows"] as? [Any]
        var missingIdentity = false
        reading.rows = (records ?? []).compactMap { value in
            guard let raw = value as? [String: Any],
                  let identity = raw["identity"] as? String, !identity.isEmpty else {
                missingIdentity = true
                return nil
            }
            return BearerStatusRow(
                identity: identity,
                kind: raw["kind"] as? String,
                problem: raw["problem"] as? String,
                active: jsonBool(raw["active"]),
                expired: jsonBool(raw["expired"]),
                expiresAt: raw["expiresAt"] as? String,
                mcpAccept: jsonBool(raw["mcpAccept"]),
                paused: jsonBool(raw["paused"]),
                missingRecords: (raw["missingRecords"] as? [String]) ?? [],
                mismatchCount: raw["mismatchCount"] as? Int)
        }
        if records == nil || missingIdentity {
            reading.problem = reading.problem ?? "The poll did not provide a complete list of bearer identities."
        }
        reading.seatTools = ((object["seatTools"] as? [[String: Any]]) ?? []).compactMap { raw in
            guard let seat = raw["seat"] as? String else { return nil }
            // One malformed value must not erase the valid tools or leave an empty row looking healthy:  it reads "unknown".
            let states = ((raw["tools"] as? [String: Any]) ?? [:]).mapValues { ($0 as? String) ?? "unknown" }
            return SeatToolsRow(seat: seat, problem: raw["problem"] as? String, tools: SeatToolsOrder.sorted(states))
        }
        reading.findings = ((object["findings"] as? [[String: Any]]) ?? []).compactMap { raw in
            guard let seat = raw["seat"] as? String, let tool = raw["tool"] as? String else { return nil }
            return SeatToolFinding(seat: seat, tool: tool, state: (raw["state"] as? String) ?? "missing")
        }
        reading.seatToolsError = (object["seatToolsError"] as? String)?.replacingOccurrences(of: "_", with: " ")
        reading.alarms = ((object["alarms"] as? [[String: Any]]) ?? []).compactMap { raw in
            guard let key = raw["key"] as? String else { return nil }
            return BearerStatusAlarm(key: key, summary: (raw["summary"] as? String) ?? key, since: raw["since"] as? String)
        }
        if let generatedAt = reading.generatedAt {
            let age = now.timeIntervalSince(generatedAt)
            reading.isCurrent = age >= -60 && age <= TimeInterval(BearerStatusContract.maxAgeSeconds)
        } else {
            reading.problem = reading.problem ?? "The bearer status file has no time, so it is not current."
        }
        return reading
    }

    private static func jsonBool(_ value: Any?) -> Bool? {
        guard let number = value as? NSNumber, CFGetTypeID(number) == CFBooleanGetTypeID() else { return nil }
        return number.boolValue
    }
}

/// Keeps the local waiting gate across visits to the Bearers panel.
@MainActor
final class BearerActionGate: ObservableObject {
    static let shared = BearerActionGate()

    @Published var running = false
    @Published private(set) var awaitingObservation: [String: Date] = [:]

    func waitForObservation(of identity: String, after date: Date) {
        awaitingObservation[identity] = date
    }

    func observe(_ reading: BearerStatusReading) {
        guard reading.canConfirmAction, let observed = reading.generatedAt else { return }
        let waiting = awaitingObservation.filter { _, completedAt in observed <= completedAt }
        if waiting != awaitingObservation { awaitingObservation = waiting }
    }
}
