import Foundation

public enum SeatEvidenceKind: String, CaseIterable, Codable, Hashable, Sendable {
    case instructions, hooks, mcp, skills, subagents, permissions, inventory

    public static let complianceKinds: [Self] = [.instructions, .hooks, .mcp, .skills, .subagents, .permissions]

    public var title: String {
        switch self {
        case .instructions: return "Instructions"
        case .hooks: return "Hooks"
        case .mcp: return "MCP"
        case .skills: return "Skills"
        case .subagents: return "Sub-Agents"
        case .permissions: return "Permissions"
        case .inventory: return "Inventory"
        }
    }
}

public enum SeatEvidenceState: String, CaseIterable, Codable, Hashable, Sendable {
    case passed, drift, missing, unproven, unsupported, unknown, covered

    public var title: String {
        switch self {
        case .passed: return "Passed"
        case .drift: return "Drifted"
        case .missing: return "Missing"
        case .unproven: return "Unproven"
        case .unsupported: return "Unsupported"
        case .unknown: return "Unknown"
        case .covered: return "Covered"
        }
    }
}

public enum SeatEvidenceLevel: String, CaseIterable, Codable, Hashable, Sendable {
    case l0 = "L0"
    case l1 = "L1"
    case l2 = "L2"
}

public enum SeatEvidenceFreshness: Equatable, Sendable {
    case current, stale, futureDated, unknown

    public var title: String {
        switch self {
        case .current: return "Current"
        case .stale: return "Out Of Date"
        case .futureDated: return "Future-Dated"
        case .unknown: return "Age Unknown"
        }
    }
}

public struct SeatInventoryObservation: Codable, Equatable, Sendable {
    public let platform: String
    public let item: String
    public let holder: String?
    public let installed: Bool?
    public let version: String?

    public init(platform: String, item: String, holder: String?, installed: Bool?, version: String?) {
        self.platform = platform
        self.item = item
        self.holder = holder
        self.installed = installed
        self.version = version
    }

    public var installationTitle: String {
        guard let installed else { return "Installation Unknown" }
        return installed ? "Installed" : "Reported Not Installed"
    }
}

/// A host-projected observation. The observation time comes from its oldest evidence.
public struct SeatEvidenceCheck: Codable, Equatable, Identifiable, Sendable {
    public var id: String { ruleID }
    public let ruleID: String
    public let title: String
    public let kind: SeatEvidenceKind
    public let state: SeatEvidenceState
    public let source: String
    public let observedAt: Date?
    public let validThrough: Date?
    public let required: SeatEvidenceLevel?
    public let achieved: SeatEvidenceLevel?
    public let explanation: String?
    public let inventory: SeatInventoryObservation?

    public init(
        ruleID: String, title: String, kind: SeatEvidenceKind, state: SeatEvidenceState,
        source: String, observedAt: Date? = nil, validThrough: Date? = nil,
        required: SeatEvidenceLevel? = nil, achieved: SeatEvidenceLevel? = nil,
        explanation: String? = nil, inventory: SeatInventoryObservation? = nil
    ) {
        self.ruleID = ruleID
        self.title = title
        self.kind = kind
        self.state = state
        self.source = source
        self.observedAt = observedAt
        self.validThrough = validThrough
        self.required = required
        self.achieved = achieved
        self.explanation = explanation
        self.inventory = inventory
    }

    public func freshness(at now: Date) -> SeatEvidenceFreshness {
        guard let observedAt else { return .unknown }
        if observedAt > now { return .futureDated }
        guard let validThrough, validThrough >= observedAt else { return .unknown }
        return now <= validThrough ? .current : .stale
    }
}

public struct SeatEvidenceSeat: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let host: String
    public let checks: [SeatEvidenceCheck]

    public init(id: String, name: String, host: String, checks: [SeatEvidenceCheck]) {
        self.id = id
        self.name = name
        self.host = host
        self.checks = checks
    }

    public func verifiedCount(at now: Date) -> Int {
        checks.filter { $0.kind != .inventory && $0.state == .passed && $0.freshness(at: now) == .current }.count
    }
}

public enum SeatEvidenceFilter: String, CaseIterable, Identifiable, Sendable {
    case all, drifted, needsEvidence

    public var id: Self { self }

    public var title: String {
        switch self {
        case .all: return "All Checks"
        case .drifted: return "Drifted"
        case .needsEvidence: return "Needs Evidence"
        }
    }

    public func includes(_ check: SeatEvidenceCheck, at now: Date) -> Bool {
        if check.kind == .inventory {
            switch self {
            case .all: return true
            case .drifted: return false
            case .needsEvidence: return check.inventory?.installed == nil || check.freshness(at: now) != .current
            }
        }
        switch self {
        case .all: return true
        case .drifted: return check.state == .drift
        case .needsEvidence:
            switch check.state {
            case .unproven, .missing, .unknown: return true
            case .passed: return check.freshness(at: now) != .current
            case .covered, .unsupported, .drift: return false
            }
        }
    }
}

public struct SeatEvidenceMatch: Equatable, Identifiable, Sendable {
    public struct ID: Hashable, Sendable {
        public let seatID: String
        public let kind: SeatEvidenceKind
        public let ruleID: String
    }

    public let seat: SeatEvidenceSeat
    public let check: SeatEvidenceCheck

    public var id: ID {
        ID(seatID: seat.id, kind: check.kind, ruleID: check.ruleID)
    }

    public init(seat: SeatEvidenceSeat, check: SeatEvidenceCheck) {
        self.seat = seat
        self.check = check
    }
}

public struct SeatEvidenceSelection: Sendable {
    public let seats: [SeatEvidenceSeat]

    public init(seats: [SeatEvidenceSeat], selectedIDs: Set<String> = []) {
        self.seats = seats.filter { selectedIDs.isEmpty || selectedIDs.contains($0.id) }
    }

    public func matches(
        filter: SeatEvidenceFilter, at now: Date, orderedByRule: Bool = false
    ) -> [SeatEvidenceMatch] {
        let matches = seats.flatMap { seat in
            SeatEvidenceKind.allCases.flatMap { kind in
                seat.checks.filter { $0.kind == kind && filter.includes($0, at: now) }
                    .map { SeatEvidenceMatch(seat: seat, check: $0) }
            }
        }
        guard orderedByRule else { return matches }
        return SeatEvidenceKind.allCases.flatMap { kind in
            matches.filter { $0.check.kind == kind }.sorted { $0.check.ruleID < $1.check.ruleID }
        }
    }
}

public struct SeatEvidenceComparisonRule: Identifiable, Sendable {
    public struct ID: Hashable, Sendable {
        public let kind: SeatEvidenceKind
        public let ruleID: String
    }

    public let id: ID
    public let title: String
    public let matches: [SeatEvidenceMatch]

    public var kind: SeatEvidenceKind { id.kind }

    public func showsDifference(selectedSeatCount: Int, at now: Date) -> Bool {
        guard let first = matches.first?.check else { return false }
        if Set(matches.map(\.seat.id)).count < selectedSeatCount { return true }
        let firstFreshness = first.freshness(at: now)
        return matches.contains { match in
            let check = match.check
            let freshness = check.freshness(at: now)
            if let inventory = check.inventory {
                return inventory != first.inventory || inventory.installed == nil || freshness != .current
            }
            return check.state != first.state || check.required != first.required
                || check.achieved != first.achieved || freshness != firstFreshness
                || (check.state == .passed && freshness != .current)
        }
    }

    public static func group(_ matches: [SeatEvidenceMatch]) -> [SeatEvidenceComparisonRule] {
        let groups = Dictionary(grouping: matches) {
            ID(kind: $0.check.kind, ruleID: $0.check.ruleID)
        }
        return SeatEvidenceKind.allCases.flatMap { kind in
            groups.keys.filter { $0.kind == kind }.sorted { $0.ruleID < $1.ruleID }.compactMap { key in
                guard let matches = groups[key], let first = matches.first else { return nil }
                return SeatEvidenceComparisonRule(id: key, title: first.check.title, matches: matches)
            }
        }
    }
}

/// A manually shared reference for locating a check in Muster on the Mac.
public struct SeatEvidenceReviewReference: Equatable, Sendable {
    public let subjectID: String
    public let ruleID: String

    public init?(subjectID: String, ruleID: String) {
        guard Self.isIdentifier(subjectID), Self.isIdentifier(ruleID) else { return nil }
        self.subjectID = subjectID
        self.ruleID = ruleID
    }

    public var shareText: String {
        "Seat: \(subjectID)\nRule: \(ruleID)"
    }

    private static func isIdentifier(_ value: String) -> Bool {
        let alphanumeric = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
        guard let first = value.unicodeScalars.first, alphanumeric.contains(first),
              value.utf8.count <= 100 else { return false }
        let allowed = alphanumeric.union(CharacterSet(charactersIn: "-_."))
        return value.unicodeScalars.allSatisfy(allowed.contains)
    }
}
