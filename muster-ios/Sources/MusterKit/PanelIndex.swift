import Foundation

/// One panel's rows, indexed once so a list can filter, look up and sort without
/// rebuilding the array on every change.
///
/// The index is built from the panel's rows in one pass.  A caller keeps it for as
/// long as it keeps the snapshot, so a keystroke costs one scan over precomputed
/// text and a row change costs one lookup, never a join back over every row.
public struct PanelIndex: Equatable, Sendable {
    public let rows: [ReadingRow]
    private let positions: [String: Int]
    private let haystacks: [String]

    public init(rows: [ReadingRow]) {
        self.rows = rows
        var positions = [String: Int](minimumCapacity: rows.count)
        var haystacks = [String]()
        haystacks.reserveCapacity(rows.count)
        for (offset, row) in rows.enumerated() {
            // The first row wins, so a duplicated id never changes what a key resolves to.
            if positions[row.id] == nil { positions[row.id] = offset }
            haystacks.append(Self.haystack(for: row))
        }
        self.positions = positions
        self.haystacks = haystacks
    }

    public var count: Int { rows.count }
    public var isEmpty: Bool { rows.isEmpty }

    /// One row by its stable id, without scanning the panel.
    public func row(id: String) -> ReadingRow? {
        positions[id].map { rows[$0] }
    }

    /// Every row whose text answers every word of the query, in the panel's own order.
    public func matching(_ query: String) -> [ReadingRow] {
        let words = Self.words(in: query)
        guard !words.isEmpty else { return rows }
        var matches = [ReadingRow]()
        for (offset, haystack) in haystacks.enumerated()
        where words.allSatisfy({ haystack.contains($0) }) {
            matches.append(rows[offset])
        }
        return matches
    }

    /// The worst reading first, then the panel's own order.  The sort is stable, so a
    /// refresh that changes nothing never reorders the list under the owner's finger.
    public func sortedBySeverity(at now: Date) -> [ReadingRow] {
        rows.enumerated()
            .map { (offset: $0.offset, state: $0.element.displayState(at: now), row: $0.element) }
            .sorted { left, right in
                if left.state.severityRank != right.state.severityRank {
                    return left.state.severityRank > right.state.severityRank
                }
                return left.offset < right.offset
            }
            .map(\.row)
    }

    /// The oldest stamp in the panel.  It decides the panel's freshness, because a
    /// panel that mixes sources is only as current as its oldest report.
    public var oldestStamp: ObservationStamp? {
        rows.compactMap(\.observation).min { $0.collectedAt < $1.collectedAt }
    }

    private static func words(in query: String) -> [String] {
        query.lowercased().split(whereSeparator: \.isWhitespace).map(String.init)
    }

    private static func haystack(for row: ReadingRow) -> String {
        var text = row.title + " " + row.detail + " " + row.source
        for field in row.evidence { text += " " + field.label + " " + field.value }
        for control in row.controls { text += " " + control.title }
        return text.lowercased()
    }
}
