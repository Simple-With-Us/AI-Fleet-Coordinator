import Foundation

/// Decodable mirror of `~/.local/state/fleet-tools/server-lanes.json`,
/// written on the server by `scripts/fleet_server_lanes.py` (via
/// `fleet-server-status.timer`) and copied to the Mac by `fleet-tools-doctor.py`.
struct ServerLanesDocument: Decodable, Equatable {
    static let expectedTool = "fleet-server-lanes"
    static let expectedSchemaVersion = 1

    let schemaVersion: Int
    let tool: String
    let host: FleetHost?
    let generatedAt: String
    let truncated: Bool?
    let totalLanes: Int?
    let lanes: FleetViewEnvelope.Section<FleetViewEnvelope.Lane>

    private enum CodingKeys: String, CodingKey {
        case schemaVersion, tool, host, generatedAt, truncated, totalLanes, lanes
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        schemaVersion = try container.decode(Int.self, forKey: .schemaVersion)
        tool = try container.decode(String.self, forKey: .tool)
        guard schemaVersion == Self.expectedSchemaVersion else {
            throw DecodingError.dataCorruptedError(
                forKey: .schemaVersion, in: container,
                debugDescription: "Unsupported server-lanes schemaVersion \(schemaVersion)."
            )
        }
        guard tool == Self.expectedTool else {
            throw DecodingError.dataCorruptedError(
                forKey: .tool, in: container,
                debugDescription: "Expected tool \(Self.expectedTool), got \(tool)."
            )
        }
        if container.contains(.host) {
            host = FleetHost(reportValue: try? container.decodeIfPresent(String.self, forKey: .host))
        } else {
            host = .server
        }
        generatedAt = try container.decode(String.self, forKey: .generatedAt)
        truncated = try? container.decodeIfPresent(Bool.self, forKey: .truncated)
        totalLanes = try? container.decodeIfPresent(Int.self, forKey: .totalLanes)
        lanes = try container.decode(FleetViewEnvelope.Section<FleetViewEnvelope.Lane>.self, forKey: .lanes)
    }

    static func == (lhs: ServerLanesDocument, rhs: ServerLanesDocument) -> Bool {
        lhs.schemaVersion == rhs.schemaVersion
            && lhs.tool == rhs.tool
            && lhs.host == rhs.host
            && lhs.generatedAt == rhs.generatedAt
            && lhs.truncated == rhs.truncated
            && lhs.totalLanes == rhs.totalLanes
            && lhs.lanes.state == rhs.lanes.state
            && lhs.lanes.reason == rhs.lanes.reason
            && lhs.lanes.items == rhs.lanes.items
    }
}

/// Outcome of reading the Mac's copied `server-lanes.json`.
enum ServerLanesReading: Equatable {
    case current(ServerLanesDocument, generatedAt: Date)
    case stale(ServerLanesDocument, generatedAt: Date, problem: String)
    case unavailable(String)

    var currentDocument: ServerLanesDocument? {
        if case .current(let doc, _) = self { return doc }
        return nil
    }
}

enum ServerLanesReportReader {
    static let defaultRelativePath = ".local/state/fleet-tools/server-lanes.json"
    static let maxFileBytes = 512 * 1024
    static let maxAgeSeconds: TimeInterval = 45 * 60

    static func defaultURL(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> URL {
        home.appendingPathComponent(defaultRelativePath)
    }

    static func readDefault(
        home: URL = FileManager.default.homeDirectoryForCurrentUser,
        now: Date = Date()
    ) -> ServerLanesReading {
        read(at: defaultURL(home: home), now: now)
    }

    static func read(at url: URL, now: Date = Date()) -> ServerLanesReading {
        var st = stat()
        if lstat(url.path, &st) != 0 {
            if errno == ENOENT {
                return .unavailable("No server lanes report has been copied to this Mac yet.")
            }
            return .unavailable("Server lanes report could not be inspected (\(String(cString: strerror(errno)))).")
        }
        let fileType = st.st_mode & S_IFMT
        if fileType == S_IFLNK {
            return .unavailable("Server lanes report is a symbolic link and was refused.")
        }
        if fileType != S_IFREG {
            return .unavailable("Server lanes report is not a regular file.")
        }
        if st.st_size > Int64(maxFileBytes) {
            return .unavailable("Server lanes report is larger than \(maxFileBytes) bytes.")
        }
        let data: Data
        do {
            data = try Data(contentsOf: url)
        } catch {
            return .unavailable("Server lanes report could not be read: \(error.localizedDescription)")
        }
        return parse(data, now: now)
    }

    static func parse(_ data: Data, now: Date = Date()) -> ServerLanesReading {
        let doc: ServerLanesDocument
        do {
            doc = try JSONDecoder().decode(ServerLanesDocument.self, from: data)
        } catch {
            return .unavailable("Server lanes report could not be decoded: \(error.localizedDescription)")
        }
        guard let generatedAt = FleetTime.parse(doc.generatedAt) else {
            return .unavailable("Server lanes report has an unreadable timestamp.")
        }
        let age = now.timeIntervalSince(generatedAt)
        if age > maxAgeSeconds {
            let minutes = Int(age / 60)
            return .stale(doc, generatedAt: generatedAt,
                          problem: "Server lanes report is \(minutes) minutes old (older than 45 minutes).")
        }
        if age < -300 {
            return .unavailable("Server lanes report timestamp is ahead of this Mac's clock.")
        }
        return .current(doc, generatedAt: generatedAt)
    }
}
