public struct FleetSnapshot: Equatable, Sendable {
    public enum State: Equatable, Sendable {
        case healthy, attention, unavailable
    }

    public struct Reading: Identifiable, Equatable, Sendable {
        public let id: String
        public let title: String
        public let state: State

        public init(id: String, title: String, state: State) {
            self.id = id
            self.title = title
            self.state = state
        }
    }

    public let isSample: Bool
    public let mac: State
    public let server: State
    public let services: [Reading]
    public let seats: [Reading]

    public static let disconnected = Self(
        isSample: false, mac: .unavailable, server: .unavailable, services: [], seats: []
    )

    /// The labeled sample, available in every configuration.  No app surface reads it;
    /// a Release preview reaches the sample through `CompanionSnapshot.fixture`.
    public static let sample = Self(
        isSample: true, mac: .healthy, server: .attention,
        services: [
            .init(id: "mac-1", title: "Sample Mac service", state: .healthy),
            .init(id: "server-1", title: "Sample server service", state: .attention),
        ],
        seats: [
            .init(id: "seat-1", title: "Sample seat 1", state: .healthy),
            .init(id: "seat-2", title: "Sample seat 2", state: .unavailable),
        ]
    )
}
