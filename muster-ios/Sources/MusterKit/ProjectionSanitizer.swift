import Foundation

/// Shared, pure allowlist and path-scrubbing utilities for reading publishers.
///
/// Mirrors `PublishedReadings`'s own strict character sets so a Mac or server publisher
/// can sanitize and validate values once, before sealing them, instead of re-implementing
/// separate rules per platform.
public enum ProjectionSanitizer {
    private static let identifierSet = CharacterSet(
        charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.@"
    )
    private static let labelSet = CharacterSet(
        charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 -_.@():+[]?"
    )

    private static let hostPathRegex = try? NSRegularExpression(
        pattern: #"(?:(?<=^)|(?<=[\s(\["'=:]))(?:~/(?:[^\s)\]"',;]+)?|/(?:Users|home|mnt|private|var|etc|tmp|opt|Volumes)(?:/[^\s)\]"',;]*)?)"#
    )

    /// 1 to 140 UTF-8 bytes of ASCII letters, digits, `-`, `_`, `.` and `@`; never `.` or `..`.
    public static func identifier(_ value: String?) -> String? {
        guard let value,
              (1...140).contains(value.utf8.count),
              value != ".",
              value != ".." else {
            return nil
        }
        return value.unicodeScalars.allSatisfy(identifierSet.contains) ? value : nil
    }

    /// 1 to 140 UTF-8 bytes of safe ASCII label characters with no host path characters.
    public static func label(_ value: String?) -> String? {
        guard let value,
              (1...140).contains(value.utf8.count),
              !containsHostPath(value) else {
            return nil
        }
        return value.unicodeScalars.allSatisfy(labelSet.contains) ? value : nil
    }

    /// Returns true when `text` contains path separators or common host path prefixes.
    public static func containsHostPath(_ text: String) -> Bool {
        if text.contains("/") || text.contains("\\") {
            return true
        }
        guard let regex = hostPathRegex else { return false }
        let range = NSRange(text.startIndex..<text.endIndex, in: text)
        return regex.firstMatch(in: text, range: range) != nil
    }

    /// Replaces Unix/home path segments with `<path>` and collapses repeated whitespace.
    public static func scrubHostPaths(_ text: String) -> String {
        var result = text
        if let regex = hostPathRegex {
            let range = NSRange(result.startIndex..<result.endIndex, in: result)
            result = regex.stringByReplacingMatches(in: result, range: range, withTemplate: "[path]")
        }
        // Any remaining raw path separators are replaced so output stays free of local paths.
        result = result.replacingOccurrences(of: "/", with: " ")
        result = result.replacingOccurrences(of: "\\", with: " ")
        return result.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
    }

    /// Extracts only the final path component when given a path-like executable name, then
    /// validates it with `identifier(_:)`.
    public static func basenameIfPath(_ value: String?) -> String? {
        guard let value, !value.isEmpty else { return nil }
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let last = trimmed.split(whereSeparator: { $0 == "/" || $0 == "\\" }).last.map(String.init)
        return identifier(last)
    }
}
