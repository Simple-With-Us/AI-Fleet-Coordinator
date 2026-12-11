import Foundation

/// The existing Mac Operator refresh report. This is not the Worker cache or server ingest.
struct OperatorLinearReport: Decodable {
    enum State: String, Decodable {
        case ok, nearExpiry = "near_expiry", expired, noWriteScope = "no_write_scope", missing

        var label: String {
            switch self {
            case .ok: return "OK"
            case .nearExpiry: return "Near expiry"
            case .expired: return "Expired"
            case .noWriteScope: return "Missing write scope"
            case .missing: return "Missing token"
            }
        }
    }

    struct Seat: Decodable {
        let state: State
        let daysLeft: Double?
        enum CodingKeys: String, CodingKey { case state; case daysLeft = "days_left" }
    }

    enum Verdict: Equatable { case unknown, healthy, warning, failure }

    let mode: String
    let ranAt: TimeInterval
    let seats: [String: Seat]
    let results: [String: String]
    enum CodingKeys: String, CodingKey { case mode, seats, results; case ranAt = "ran_at" }

    // Daily job, allowing six hours for delays without masking a missed day.
    static let maxAge: TimeInterval = 30 * 60 * 60
    var checkedAt: Date { Date(timeIntervalSince1970: ranAt) }

    func verdict(now: Date) -> Verdict {
        let age = now.timeIntervalSince(checkedAt)
        guard mode == "apply", (0...Self.maxAge).contains(age), !seats.isEmpty else { return .unknown }
        if results["refused"] != nil || results.values.contains(where: { $0.hasPrefix("failed:") }) {
            return .failure
        }
        guard Set(results.keys) == Set(seats.keys), results.values.allSatisfy({
            $0 == "kept" || $0 == "refreshed" || $0.hasPrefix("warning:")
        }) else { return .unknown }
        if seats.values.contains(where: { [.expired, .noWriteScope, .missing].contains($0.state) }) {
            return .failure
        }
        if seats.values.contains(where: { $0.state == .nearExpiry }) ||
            results.values.contains(where: { $0.hasPrefix("warning:") }) {
            return .warning
        }
        return .healthy
    }

    static func reportURL() -> URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/state/fleet-tools/linear-token-status.json")
    }

    static func read(at url: URL) -> Self? {
        guard let file = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? file.close() }
        // Bound the read even if a bad writer replaces this small status file.
        let maximum = 64 * 1024
        guard let data = try? file.read(upToCount: maximum + 1), data.count <= maximum else { return nil }
        return try? JSONDecoder().decode(Self.self, from: data)
    }
}
