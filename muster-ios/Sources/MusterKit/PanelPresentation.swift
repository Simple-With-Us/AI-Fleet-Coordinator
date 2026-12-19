import Foundation

/// What a panel screen is showing right now.
public enum PanelState: String, Equatable, Sendable {
    /// Nothing has arrived yet and a read is in flight.
    case loading
    /// The source has reported no readings.
    case empty
    /// The report is older than the window its own source carries, or it came from the
    /// saved copy and no fresh report has replaced it yet.
    case stale
    /// The last fetch failed.  The cached report is still shown.
    case error
    /// A current report with rows.
    case content
}

/// A panel screen's state, its banner and the rows it may show.
///
/// The states are decided here, in the model, so every panel screen answers the same
/// question the same way and the answers are tested without a simulator.
public struct PanelPresentation: Equatable, Sendable {
    public let state: PanelState
    public let banner: String?
    public let index: PanelIndex
    public let freshness: ReadingFreshness?

    public var rows: [ReadingRow] { index.rows }

    public init(
        index: PanelIndex,
        freshness: ReadingFreshness? = nil,
        isLoading: Bool = false,
        lastFetchFailed: Bool = false,
        restoredFromCache: Bool = false,
        now: Date
    ) {
        self.index = index
        let resolved = freshness ?? ReadingFreshness(index.oldestStamp)
        self.freshness = resolved
        if isLoading && index.isEmpty {
            state = .loading
            banner = "Checking for a new report."
        } else if lastFetchFailed {
            state = .error
            banner = Self.errorText(freshness: resolved, hasRows: !index.isEmpty)
        } else if index.isEmpty {
            state = .empty
            banner = "No readings have been reported."
        } else if restoredFromCache {
            state = .stale
            banner = Self.savedText(freshness: resolved)
        } else if resolved?.isStale(at: now) == true {
            state = .stale
            banner = Self.staleText(freshness: resolved)
        } else {
            state = .content
            banner = nil
        }
    }

    public init(
        rows: [ReadingRow],
        freshness: ReadingFreshness? = nil,
        isLoading: Bool = false,
        lastFetchFailed: Bool = false,
        restoredFromCache: Bool = false,
        now: Date
    ) {
        self.init(
            index: PanelIndex(rows: rows), freshness: freshness, isLoading: isLoading,
            lastFetchFailed: lastFetchFailed, restoredFromCache: restoredFromCache, now: now
        )
    }

    private static func staleText(freshness: ReadingFreshness?) -> String {
        guard let freshness else {
            return "This report is past its freshness window."
        }
        return freshness.updatedText + ".\u{00A0} This report is past its freshness window."
    }

    private static func savedText(freshness: ReadingFreshness?) -> String {
        guard let freshness else {
            return "Showing the last saved report.\u{00A0} Waiting for a new report."
        }
        return "Saved report from " + ReadingClock.time(freshness.collectedAt)
            + ".\u{00A0} Waiting for a new report."
    }

    private static func errorText(freshness: ReadingFreshness?, hasRows: Bool) -> String {
        guard hasRows, let freshness else {
            return "The last check failed.\u{00A0} No report is saved."
        }
        return "The last check failed.\u{00A0} Showing the report from "
            + ReadingClock.time(freshness.collectedAt) + "."
    }
}
