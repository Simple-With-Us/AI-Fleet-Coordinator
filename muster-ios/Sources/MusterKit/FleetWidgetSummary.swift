import Foundation

/// A short-lived local projection of a report already accepted by Muster.
/// No identifiers, hostnames, raw evidence, routes or action outcomes cross into the widget.
public struct FleetWidgetSummary: Codable, Equatable, Sendable {
    public static let kind = "MusterFleetGlance"

    public enum Status: Codable, Equatable, Sendable {
        case reported, attention, incomplete
        #if DEBUG
        case sample(pending: Int)
        #endif
    }

    public let status: Status
    public let collectedAt: Date
    public var expiresAt: Date { collectedAt.addingTimeInterval(15 * 60) }

    public func isCurrent(at date: Date) -> Bool {
        collectedAt <= date && date < expiresAt
    }

    #if DEBUG
    public static func sample(pending: Int, at date: Date) -> Self? {
        guard pending >= 0 else { return nil }
        return Self(status: .sample(pending: pending), collectedAt: date)
    }
    #endif

    #if os(iOS)
    private static var fileURL: URL? {
        #if DEBUG
        let name = "muster-debug-glance-v1.json"
        #else
        let name = "muster-glance-v1.json"
        #endif
        return FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: "group.com.simplewithus.muster")?
            .appendingPathComponent(name)
    }

    public static func read() -> Self? {
        guard let url = fileURL, let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Self.self, from: data)
    }

    /// The app is the only writer. Disconnecting also invalidates the extension's timeline.
    @discardableResult
    public static func publish(_ summary: Self?) -> Bool {
        guard let url = fileURL else { return false }
        do {
            if let summary {
                guard read() != summary else { return false }
                try JSONEncoder().encode(summary).write(to: url, options: [.atomic, .completeFileProtection])
            } else {
                try FileManager.default.removeItem(at: url)
            }
            return true
        } catch let error as CocoaError where error.code == .fileNoSuchFile && summary == nil {
            return false
        } catch {
            // Reload even if protection prevents access. The widget must recheck the file.
            return true
        }
    }
    #endif
}
