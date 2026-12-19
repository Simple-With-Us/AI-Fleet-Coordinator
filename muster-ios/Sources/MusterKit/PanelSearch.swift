import Foundation

/// Quick Open for the phone: one field that finds a panel by its name or its keywords.
///
/// It mirrors the Mac's Quick Open ranking (whole title, then a title prefix, then a
/// title part, then a keyword or scope match) and it uses the keywords the phone's own
/// model carries, so a panel is found by the same words on both surfaces.
public enum PanelSearch {
    /// The three tabs that list panels.
    public static let defaultTabs: [PhoneTab] = [.mac, .server, .fleet]

    private static let scopeWords: Set<String> = ["mac", "macos", "local", "server", "hetzner", "fleet"]

    /// Every panel in the given tabs that answers the query, best match first.
    public static func panels(
        matching query: String, in tabs: [PhoneTab] = PanelSearch.defaultTabs
    ) -> [PhoneDestination] {
        let candidates = tabs.flatMap { PhoneDestination.listed(in: $0) }
        let words = searchWords(in: query)
        guard !words.isEmpty else { return candidates }
        let phrase = words.joined(separator: " ")
        let matched = candidates.enumerated().compactMap { index, panel -> (Int, Int, PhoneDestination)? in
            let title = searchWords(in: panel.title).joined(separator: " ")
            let scope = scopeWords(for: panel)
            let haystack = ([title] + scope + searchWords(in: panel.searchTerms)).joined(separator: " ")
            // A scope word names a place, so it must match the panel's place and never
            // a keyword that merely mentions the word.
            guard words.allSatisfy({ word in
                scopeWords.contains(word) ? scope.contains(word) : haystack.contains(word)
            }) else { return nil }
            let rank: Int
            if title == phrase {
                rank = 0
            } else if title.hasPrefix(phrase) {
                rank = 1
            } else if title.contains(phrase) {
                rank = 2
            } else {
                rank = words.contains(where: title.contains) ? 3 : 4
            }
            return (rank, index, panel)
        }
        return matched.sorted { ($0.0, $0.1) < ($1.0, $1.1) }.map(\.2)
    }

    private static func scopeWords(for panel: PhoneDestination) -> [String] {
        switch panel.tab {
        case .mac: return ["mac", "macos", "local"]
        case .server: return ["server", "hetzner"]
        case .fleet: return ["fleet"]
        case .overview, .actions: return []
        }
    }

    private static func searchWords(in text: String) -> [String] {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: Locale(identifier: "en_US"))
            .split(whereSeparator: \.isWhitespace)
            .map(String.init)
    }
}
