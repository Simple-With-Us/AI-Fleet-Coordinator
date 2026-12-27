// URL is Sendable on the Apple platforms this app ships on; the Linux toolchain that
// runs the package tests still reports it as preconcurrency.
@preconcurrency import Foundation
import Dispatch

/// One serial queue for every cache file operation.  The work runs there instead of
/// on the caller's executor, and operations land in the order they were asked for, so
/// a save that started before a removal cannot finish after it and recreate the file.
private let snapshotCacheQueue = DispatchQueue(label: "services.muster.snapshot-cache", qos: .utility)

/// Where the phone keeps the last verified report between launches.
///
/// The store owns this protocol, so a test can point it at a temporary directory and a
/// caller can replace it.  Nothing here is ever fatal: a missing, damaged or foreign
/// file reads as no cache at all.
///
/// Every requirement is asynchronous and isolated to no actor, so the read, the JSON
/// encode and the write run on a background executor instead of on the caller's actor.
/// A caller on the main actor therefore never holds a frame while a multi-megabyte
/// report is decoded or written.

public protocol SnapshotCaching: Sendable {
    func loadSnapshot() async -> CompanionSnapshot?
    @discardableResult func saveSnapshot(_ snapshot: CompanionSnapshot) async -> Bool
    @discardableResult func removeSnapshot() async -> Bool
}

/// The last verified snapshot, written under the app's Application Support directory.
public struct FileSnapshotCache: SnapshotCaching, Sendable {
    /// A file larger than this is not a report this app wrote.
    public static let maximumBytes = 8 * 1_048_576

    public let url: URL?

    public init(url: URL?) {
        self.url = url
    }

    public static var defaultURL: URL? {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
            .appendingPathComponent("MusterIOS", isDirectory: true)
            .appendingPathComponent("last-verified-report-v1.json")
    }

    public func loadSnapshot() async -> CompanionSnapshot? {
        await Self.perform { self.loadFromDisk() }
    }

    private func loadFromDisk() -> CompanionSnapshot? {
        guard let url, let data = try? Data(contentsOf: url), data.count <= Self.maximumBytes else {
            return nil
        }
        guard let cached = try? JSONDecoder().decode(CachedSnapshot.self, from: data),
              cached.format == CachedSnapshot.currentFormat else { return nil }
        return cached.snapshot
    }

    /// Only a verified report is written.  A sample or a disconnected view is not one.
    @discardableResult
    public func saveSnapshot(_ snapshot: CompanionSnapshot) async -> Bool {
        await Self.perform { self.saveToDisk(snapshot) }
    }

    @discardableResult
    private func saveToDisk(_ snapshot: CompanionSnapshot) -> Bool {
        guard let url, snapshot.connection == .reported else { return false }
        do {
            try FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            let data = try JSONEncoder().encode(CachedSnapshot(snapshot))
            guard data.count <= Self.maximumBytes else { return false }
            try data.write(to: url, options: Self.writeOptions)
            return true
        } catch {
            return false
        }
    }

    @discardableResult
    public func removeSnapshot() async -> Bool {
        await Self.perform { self.removeFromDisk() }
    }

    @discardableResult
    private func removeFromDisk() -> Bool {
        guard let url else { return false }
        do {
            try FileManager.default.removeItem(at: url)
            return true
        } catch {
            return false
        }
    }

    /// Runs one file operation on the cache queue and hands its result back, so the
    /// caller's executor is never the one reading, decoding, encoding or writing.
    private static func perform<T: Sendable>(_ work: @escaping @Sendable () -> T) async -> T {
        await withCheckedContinuation { continuation in
            snapshotCacheQueue.async { continuation.resume(returning: work()) }
        }
    }

    private static var writeOptions: Data.WritingOptions {
        #if os(iOS)
        // Readings need the phone unlocked, so the cache carries complete protection.
        return [.atomic, .completeFileProtection]
        #else
        return [.atomic]
        #endif
    }
}

/// The saved shape of a snapshot.
///
/// Control offers are never written: a saved report can never enable an action.  Every
/// other field the snapshot holds comes back exactly as it went in.
struct CachedSnapshot: Codable {
    static let currentFormat = 1

    let format: Int
    let connection: String
    let banner: String
    let mac: CachedPlace
    let server: CachedPlace
    let verdict: String
    let refreshedNote: String
    let operatorPaused: Bool
    let inFlightTitle: String?
    let services: [CachedRow]
    let agents: [CachedRow]
    let grid: [CachedRow]
    let drift: [CachedRow]
    let seatSetup: [CachedRow]
    let units: [CachedRow]
    let operatorRows: [CachedRow]
    let resources: [CachedRow]
    let updates: [CachedRow]
    let apps: [CachedRow]
    let seats: [CachedRow]
    let knobs: [CachedRow]
    let tools: [CachedRow]
    let processes: [CachedRow]
    let machines: [CachedRow]
    let bearers: [CachedRow]
    let about: [CachedRow]
    let history: [CachedAudit]
    let seatEvidence: [SeatEvidenceSeat]

    init(_ snapshot: CompanionSnapshot) {
        format = Self.currentFormat
        connection = snapshot.connection.rawValue
        banner = snapshot.banner
        mac = CachedPlace(snapshot.mac)
        server = CachedPlace(snapshot.server)
        verdict = snapshot.verdict
        refreshedNote = snapshot.refreshedNote
        operatorPaused = snapshot.operatorPaused
        inFlightTitle = snapshot.inFlightTitle
        services = snapshot.services.map(CachedRow.init)
        agents = snapshot.agents.map(CachedRow.init)
        grid = snapshot.grid.map(CachedRow.init)
        drift = snapshot.drift.map(CachedRow.init)
        seatSetup = snapshot.seatSetup.map(CachedRow.init)
        units = snapshot.units.map(CachedRow.init)
        operatorRows = snapshot.operatorRows.map(CachedRow.init)
        resources = snapshot.resources.map(CachedRow.init)
        updates = snapshot.updates.map(CachedRow.init)
        apps = snapshot.apps.map(CachedRow.init)
        seats = snapshot.seats.map(CachedRow.init)
        knobs = snapshot.knobs.map(CachedRow.init)
        tools = snapshot.tools.map(CachedRow.init)
        processes = snapshot.processes.map(CachedRow.init)
        machines = snapshot.machines.map(CachedRow.init)
        bearers = snapshot.bearers.map(CachedRow.init)
        about = snapshot.about.map(CachedRow.init)
        history = snapshot.history.map(CachedAudit.init)
        seatEvidence = snapshot.seatEvidence
    }

    /// Nil when a field names something this build does not know, so a file from a
    /// newer or damaged build reads as no cache at all.
    var snapshot: CompanionSnapshot? {
        guard connection == Connection.reported.rawValue,
              let macCard = mac.placeCard, let serverCard = server.placeCard,
              let servicesRows = services.rows, let agentRows = agents.rows, let gridRows = grid.rows,
              let driftRows = drift.rows, let seatSetupRows = seatSetup.rows, let unitRows = units.rows,
              let operatorRowsList = operatorRows.rows, let resourceRows = resources.rows,
              let updateRows = updates.rows, let appRows = apps.rows, let seatRows = seats.rows,
              let knobRows = knobs.rows, let toolRows = tools.rows, let processRows = processes.rows,
              let machineRows = machines.rows, let bearerRows = bearers.rows, let aboutRows = about.rows,
              let historyRows = history.rows else { return nil }
        var restored = CompanionSnapshot(
            connection: .reported, banner: banner, mac: macCard, server: serverCard, verdict: verdict,
            refreshedNote: refreshedNote, operatorPaused: operatorPaused, inFlightTitle: nil,
            services: servicesRows, agents: agentRows, grid: gridRows, drift: driftRows,
            seatSetup: seatSetupRows, units: unitRows, operatorRows: operatorRowsList,
            resources: resourceRows, updates: updateRows, apps: appRows, seats: seatRows,
            knobs: knobRows, tools: toolRows, processes: processRows, machines: machineRows,
            bearers: bearerRows, history: historyRows, about: aboutRows
        )
        restored.seatEvidence = seatEvidence
        // A saved report never claims to be a live one.
        restored.banner = "Saved report.\u{00A0} No host is connected."
        restored.refreshedNote = "Showing the last saved report."
        return restored
    }
}

struct CachedPlace: Codable {
    let state: String
    let line: String
    let source: String

    init(_ card: PlaceCard) {
        state = card.state.rawValue
        line = card.line
        source = card.source
    }

    var placeCard: PlaceCard? {
        guard let state = ReadingState(rawValue: state) else { return nil }
        return PlaceCard(state: state, line: line, source: source)
    }
}

struct CachedRow: Codable {
    let id: String
    let title: String
    let detail: String
    let state: String
    let source: String
    let observation: CachedStamp?
    let recovery: String?
    let evidence: [CachedField]
    let related: [ReadingKey]
    let seatID: String?
    let ruleID: String?

    init(_ row: ReadingRow) {
        id = row.id
        title = row.title
        detail = row.detail
        state = row.state.rawValue
        source = row.source
        observation = row.observation.map(CachedStamp.init)
        recovery = row.recovery?.rawValue
        evidence = row.evidence.map(CachedField.init)
        related = row.related
        seatID = row.seatID
        ruleID = row.ruleID
    }

    var row: ReadingRow? {
        guard let state = ReadingState(rawValue: state) else { return nil }
        var restored = ReadingRow(id: id, title: title, detail: detail, state: state, source: source)
        restored.observation = observation?.stamp
        restored.recovery = recovery.flatMap { ReportRecovery(rawValue: $0) }
        restored.evidence = evidence.map(\.field)
        restored.related = related
        restored.seatID = seatID
        restored.ruleID = ruleID
        return restored
    }
}

struct CachedStamp: Codable {
    let collectedAt: Date
    let validFor: TimeInterval
    let generation: String

    init(_ stamp: ObservationStamp) {
        collectedAt = stamp.collectedAt
        validFor = stamp.validFor
        generation = stamp.generation
    }

    var stamp: ObservationStamp {
        ObservationStamp(collectedAt: collectedAt, validFor: validFor, generation: generation)
    }
}

struct CachedField: Codable {
    let label: String
    let value: String

    init(_ field: EvidenceField) {
        label = field.label
        value = field.value
    }

    var field: EvidenceField { EvidenceField(label, value) }
}

struct CachedAudit: Codable {
    let id: String
    let title: String
    let detail: String
    let state: String
    let when: String

    init(_ row: AuditRow) {
        id = row.id
        title = row.title
        detail = row.detail
        state = row.state.rawValue
        when = row.when
    }

    var row: AuditRow? {
        guard let state = ReadingState(rawValue: state) else { return nil }
        return AuditRow(id: id, title: title, detail: detail, state: state, when: when)
    }
}

private extension Array where Element == CachedRow {
    var rows: [ReadingRow]? {
        var restored = [ReadingRow]()
        restored.reserveCapacity(count)
        for cached in self {
            guard let row = cached.row else { return nil }
            restored.append(row)
        }
        return restored
    }
}

private extension Array where Element == CachedAudit {
    var rows: [AuditRow]? {
        var restored = [AuditRow]()
        restored.reserveCapacity(count)
        for cached in self {
            guard let row = cached.row else { return nil }
            restored.append(row)
        }
        return restored
    }
}
