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
    public var expiresAt: Date {
        #if DEBUG
        if case .sample = status { return collectedAt.addingTimeInterval(15 * 60) }
        #endif
        // ObservationStamp includes the deadline.  Schedule the first expired instant.
        let deadline = collectedAt.addingTimeInterval(PublishedReadings.serverStatusLifetime)
        return Date(timeIntervalSinceReferenceDate: deadline.timeIntervalSinceReferenceDate.nextUp)
    }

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
    static var sharedContainerURL: URL? {
        FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: "group.com.simplewithus.muster")
    }

    private static var fileURL: URL? {
        #if DEBUG
        let name = "muster-debug-glance-v1.json"
        #else
        let name = "muster-glance-v1.json"
        #endif
        return sharedContainerURL?.appendingPathComponent(name)
    }

    public static func read() -> Self? {
        fileURL.flatMap { read(from: $0) }
    }

    private static func read(from url: URL) -> Self? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Self.self, from: data)
    }

    /// The app is the only writer. Disconnecting also invalidates the extension's timeline.
    @discardableResult
    public static func publish(_ summary: Self?) -> Bool {
        guard let url = fileURL else { return false }
        return publish(summary, to: url)
    }

    @discardableResult
    static func publish(_ summary: Self?, to url: URL) -> Bool {
        do {
            if let summary {
                // Equal payloads still migrate if this file has the old protection class.
                if read(from: url) == summary, hasGlanceProtection(at: url) {
                    return false
                }
                try JSONEncoder().encode(summary).write(
                    to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication]
                )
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

    private static func hasGlanceProtection(at url: URL) -> Bool {
        let value = (try? FileManager.default.attributesOfItem(atPath: url.path))?[.protectionKey]
        let protection = (value as? FileProtectionType)?.rawValue ?? value as? String
        return protection == FileProtectionType.completeUntilFirstUserAuthentication.rawValue
    }
    #endif
}
