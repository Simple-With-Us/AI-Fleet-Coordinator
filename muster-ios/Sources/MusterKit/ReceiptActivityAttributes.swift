#if os(iOS) && canImport(ActivityKit)
import ActivityKit
import Foundation

/// The Lock Screen projection has no identifier, target, progress log, or final result.
public struct ReceiptActivityAttributes: ActivityAttributes {
    public struct ContentState: Codable, Hashable {
        public init() {}
    }

    public init() {}
}

#if DEBUG
/// The fixture widget shares only aggregate pending work and the summary's timestamp.
public struct FixtureWidgetSummary: Codable, Equatable, Sendable {
    public static let kind = "MusterFleetGlance"
    public let pendingCount: Int
    public let collectedAt: Date
    public var expiresAt: Date { collectedAt.addingTimeInterval(15 * 60) }

    public func isCurrent(at date: Date) -> Bool {
        collectedAt <= date && date < expiresAt
    }

    public static func read() -> Self? {
        guard let url = fileURL, let data = try? Data(contentsOf: url),
              let summary = try? JSONDecoder().decode(Self.self, from: data),
              summary.pendingCount >= 0 else { return nil }
        return summary
    }

    /// Returns true only when the widget should reload. A missing group means this
    /// binary has no shared container and does not publish widget data.
    @discardableResult
    public static func publish(pendingCount: Int?, at date: Date = .now) -> Bool {
        guard let url = fileURL else { return false }
        if let pendingCount {
            guard pendingCount >= 0 else { return false }
            if let current = read(), current.pendingCount == pendingCount, current.isCurrent(at: date) {
                return false
            }
            let summary = Self(pendingCount: pendingCount, collectedAt: date)
            do {
                try JSONEncoder().encode(summary).write(to: url, options: [.atomic, .completeFileProtection])
                return true
            } catch {
                return false
            }
        }
        do {
            try FileManager.default.removeItem(at: url)
            return true
        } catch {
            return false
        }
    }

    private static var fileURL: URL? {
        FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: "group.com.simplewithus.muster")?
            .appendingPathComponent("muster-fixture-widget-v1.json")
    }
}
#endif
#endif
