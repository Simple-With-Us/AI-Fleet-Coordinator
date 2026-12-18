import MusterKit
import Observation

/// Keeps each evidence route's browsing state for the life of the connection.
@MainActor
@Observable
final class EvidenceSessions {
    struct Route: Hashable {
        let seatID: String?
        let ruleID: String?
        let comparison: Bool
        let drift: Bool
    }

    enum Mode: String, CaseIterable, Identifiable {
        case bySeat = "By Seat"
        case byRule = "By Rule"
        case compare = "Compare Seats"

        var id: Self { self }
    }

    struct State {
        var mode: Mode
        var filter: SeatEvidenceFilter
        var differencesOnly = true
        var selectedSeats: Set<String>
        var detailID: SeatEvidenceMatch.ID?
        var openedInitialRule = false
        var seededComparison = false

        init(route: Route) {
            mode = route.comparison ? .compare : .bySeat
            filter = route.drift ? .drifted : .all
            selectedSeats = route.seatID.map { Set([$0]) } ?? []
        }
    }

    private var routes: [Route: State] = [:]

    subscript(route: Route) -> State {
        get { routes[route] ?? State(route: route) }
        set { routes[route] = newValue }
    }

    func clear() {
        routes.removeAll()
    }
}
