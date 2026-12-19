import Foundation

// The bridge's own settings (design section 2, component 3: "Muster on the Mac (the bridge)").
//
// Default-off. With the flag off nothing here reads a key, opens a socket, starts a timer or
// answers a read request: the bridge is a set of pure functions the app may call, and the flag
// is the only thing that makes the app call them. Every stored value is a setting of the
// owner's own choosing; no key material and no credential is ever written here.

/// The keys the bridge's settings are saved under.
enum BridgeSettingsKeys {
    static let enabled = "muster.bridge.enabled"
    static let hubURL = "muster.bridge.hubURL"
    static let lastPublishAt = "muster.bridge.lastPublishAt"
    static let lastCheapAttemptAt = "muster.bridge.lastCheapAttemptAt"
    static let lastSeatsAttemptAt = "muster.bridge.lastSeatsAttemptAt"
    static let lastFleetViewAttemptAt = "muster.bridge.lastFleetViewAttemptAt"
    static let seatsReadsLeft = "muster.bridge.seatsReadsLeft"
}

/// The read budgets the design fixes (Mac Read Budgets).
enum BridgeBudgets {
    /// `refresh-cheap`: at most one read per ten minutes, counted from the last attempt, so a
    /// failed or refused attempt costs the same wait as a successful one.
    static let cheapMinimumInterval: TimeInterval = 10 * 60
    /// `refresh-seats`: at most one read per fifteen minutes.
    static let seatsMinimumInterval: TimeInterval = 15 * 60
    /// `refresh-fleet-view`: at most one read per ten minutes, counted from the last attempt.
    static let fleetViewMinimumInterval: TimeInterval = 10 * 60
    /// `refresh-seats`: at most four reads for one ask, because one seat read is one
    /// `muster-service` run and a read with about 45 seats costs one Infisical fetch and
    /// about 47 Zulip requests.
    static let seatsReadsPerAsk = 4
    /// A read request expires two minutes after it was issued.
    static let requestLifetime: TimeInterval = 2 * 60
}

/// What the bridge is set to, and what it last did.
struct BridgeSettings: Equatable {
    /// The one switch. False until the owner turns the bridge on.
    var isEnabled = false
    /// The hub's base address, as the owner typed it.
    var hubURLText = ""
    /// When the bridge last published readings, or nil when it never has.
    var lastPublishAt: Date?
    /// When `refresh-cheap` was last attempted, counted for its ten-minute floor.
    var lastCheapAttemptAt: Date?
    /// When `refresh-seats` was last attempted, counted for its fifteen-minute floor.
    var lastSeatsAttemptAt: Date?
    /// When `refresh-fleet-view` was last attempted, counted for its ten-minute floor.
    var lastFleetViewAttemptAt: Date?
    /// How many seat reads the accepted `refresh-seats` ask may still spend.
    var seatsReadsLeft = 0

    /// The hub's base address, when the saved text is one the bridge may use.
    ///
    /// https only: the hub client refuses anything else, and a plain-http address would put
    /// sealed readings on the wire in the clear.
    var hubURL: URL? {
        let trimmed = hubURLText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let url = URL(string: trimmed),
              url.scheme?.lowercased() == "https",
              let host = url.host?.lowercased(), !host.isEmpty else { return nil }
        return url
    }
}

/// Reads and writes the bridge's settings in the app's own defaults.
struct BridgeSettingsStore {
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    func load() -> BridgeSettings {
        var settings = BridgeSettings()
        settings.isEnabled = defaults.bool(forKey: BridgeSettingsKeys.enabled)
        settings.hubURLText = defaults.string(forKey: BridgeSettingsKeys.hubURL) ?? ""
        settings.lastPublishAt = defaults.object(forKey: BridgeSettingsKeys.lastPublishAt) as? Date
        settings.lastCheapAttemptAt =
            defaults.object(forKey: BridgeSettingsKeys.lastCheapAttemptAt) as? Date
        settings.lastSeatsAttemptAt =
            defaults.object(forKey: BridgeSettingsKeys.lastSeatsAttemptAt) as? Date
        settings.lastFleetViewAttemptAt =
            defaults.object(forKey: BridgeSettingsKeys.lastFleetViewAttemptAt) as? Date
        settings.seatsReadsLeft = defaults.integer(forKey: BridgeSettingsKeys.seatsReadsLeft)
        return settings
    }

    func save(_ settings: BridgeSettings) {
        defaults.set(settings.isEnabled, forKey: BridgeSettingsKeys.enabled)
        defaults.set(settings.hubURLText, forKey: BridgeSettingsKeys.hubURL)
        defaults.set(settings.lastPublishAt, forKey: BridgeSettingsKeys.lastPublishAt)
        defaults.set(settings.lastCheapAttemptAt, forKey: BridgeSettingsKeys.lastCheapAttemptAt)
        defaults.set(settings.lastSeatsAttemptAt, forKey: BridgeSettingsKeys.lastSeatsAttemptAt)
        defaults.set(settings.lastFleetViewAttemptAt, forKey: BridgeSettingsKeys.lastFleetViewAttemptAt)
        defaults.set(settings.seatsReadsLeft, forKey: BridgeSettingsKeys.seatsReadsLeft)
    }
}

/// One paired device, as the iPhone settings pane lists it. An id and a name only: no key
/// material and no fingerprint of a private key is ever shown here.
struct BridgePairedDevice: Equatable, Identifiable {
    let deviceId: String
    let name: String

    var id: String { deviceId }
}
