import Foundation

/// Where the first-run explanation keeps its dismissed flag.  A tiny protocol, so the
/// app reads the phone's own preferences and a test can use a temporary store.
public protocol OnboardingFlagStore {
    func flag(forKey key: String) -> Bool
    func setFlag(_ value: Bool, forKey key: String)
}

/// The phone's own preferences.
public struct UserDefaultsOnboardingFlags: OnboardingFlagStore {

    public let defaults: UserDefaults

    public init(defaults: UserDefaults) {
        self.defaults = defaults
    }

    public func flag(forKey key: String) -> Bool {
        defaults.bool(forKey: key)
    }

    public func setFlag(_ value: Bool, forKey key: String) {
        defaults.set(value, forKey: key)
    }
}

/// One JSON file of flags, so a test can point at a temporary directory and still
/// exercise a store that outlives the value that wrote it.  A missing or unreadable
/// file reads as "not dismissed", which shows the explanation rather than hiding it,
/// and a write that fails leaves the same safe answer.
public struct FileOnboardingFlags: OnboardingFlagStore {

    public let url: URL

    public init(url: URL) {
        self.url = url
    }

    public func flag(forKey key: String) -> Bool {
        guard let data = try? Data(contentsOf: url),
              let flags = try? JSONDecoder().decode([String: Bool].self, from: data) else {
            return false
        }
        return flags[key] ?? false
    }

    public func setFlag(_ value: Bool, forKey key: String) {
        var flags: [String: Bool] = [:]
        if let data = try? Data(contentsOf: url),
           let stored = try? JSONDecoder().decode([String: Bool].self, from: data) {
            flags = stored
        }
        flags[key] = value
        guard let data = try? JSONEncoder().encode(flags) else { return }
        try? FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try? data.write(to: url, options: .atomic)
    }
}

/// Whether the first-run explanation shows.  It shows while the phone is disconnected
/// and until the owner dismisses it once.  Dismissing it never hides pairing: the
/// disconnected screens keep a way back to this explanation and to the pairing screen.
public struct OnboardingState {

    public static let dismissedKey = "MusterIOS.onboarding.dismissed"

    private let store: OnboardingFlagStore

    public init(store: OnboardingFlagStore) {
        self.store = store
    }

    public var isDismissed: Bool {
        store.flag(forKey: Self.dismissedKey)
    }

    /// True while the explanation belongs on screen: the phone holds no paired host
    /// and the owner has not dismissed it.
    public func shows(connection: Connection) -> Bool {
        connection == .disconnected && !isDismissed
    }

    public func dismiss() {
        store.setFlag(true, forKey: Self.dismissedKey)
    }

    /// Brings the explanation back on the next disconnected launch.
    public func reset() {
        store.setFlag(false, forKey: Self.dismissedKey)
    }
}
