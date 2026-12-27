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
#endif
