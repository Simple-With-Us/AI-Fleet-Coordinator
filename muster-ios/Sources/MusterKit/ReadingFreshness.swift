import Foundation

/// How old one report is against the window its own source carries.
///
/// The window travels with the reading (`ObservationStamp.validFor`), so the server
/// sources and the Mac sources keep independent windows.  A caller never assumes one
/// window for a whole host, a whole panel or a whole screen.
public struct ReadingFreshness: Equatable, Sendable {
    public let collectedAt: Date
    public let validFor: TimeInterval

    public init(collectedAt: Date, validFor: TimeInterval) {
        self.collectedAt = collectedAt
        self.validFor = validFor
    }

    public init?(_ stamp: ObservationStamp?) {
        guard let stamp else { return nil }
        self.init(collectedAt: stamp.collectedAt, validFor: stamp.validFor)
    }

    /// The first instant at which the report is out of date.
    public var expiresAt: Date { collectedAt.addingTimeInterval(validFor) }

    public func age(at now: Date) -> TimeInterval { now.timeIntervalSince(collectedAt) }

    /// A reading is never shown as current past its own window, and a report dated
    /// after the clock is not current either.
    public func isCurrent(at now: Date) -> Bool {
        let age = now.timeIntervalSince(collectedAt)
        return validFor.isFinite && validFor > 0 && age >= 0 && age <= validFor
    }

    public func isStale(at now: Date) -> Bool { !isCurrent(at: now) }

    /// "Updated 3:42 PM" in the owner's clock: America/Chicago, 12-hour, no zone label.
    public var updatedText: String { "Updated " + ReadingClock.time(collectedAt) }
}

/// Owner-facing times.  12-hour, America/Chicago, no zone label.
public enum ReadingClock {
    public static func time(_ date: Date) -> String { formatter.string(from: date) }

    private static let formatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(identifier: "America/Chicago")
        formatter.dateFormat = "h:mm a"
        return formatter
    }()
}
