import Foundation

// MARK: - Shared Attention Rules (`muster/contract/attention-rules.json`)

public struct AttentionRuleThresholds: Codable, Equatable, Sendable {
    public let diskUsedPercent: Int
    public let memoryUsedPercent: Int
    public let trustAckOverdueSeconds: Int
    public let eventDedupWindowSeconds: Int
    public let eventMaxAgeSeconds: Int
    public let maxFutureSkewSeconds: Int

    public static let standard = AttentionRuleThresholds(
        diskUsedPercent: 85,
        memoryUsedPercent: 85,
        trustAckOverdueSeconds: 900,
        eventDedupWindowSeconds: 86_400,
        eventMaxAgeSeconds: 900,
        maxFutureSkewSeconds: 60
    )

    public init(
        diskUsedPercent: Int,
        memoryUsedPercent: Int,
        trustAckOverdueSeconds: Int,
        eventDedupWindowSeconds: Int,
        eventMaxAgeSeconds: Int,
        maxFutureSkewSeconds: Int
    ) {
        self.diskUsedPercent = diskUsedPercent
        self.memoryUsedPercent = memoryUsedPercent
        self.trustAckOverdueSeconds = trustAckOverdueSeconds
        self.eventDedupWindowSeconds = eventDedupWindowSeconds
        self.eventMaxAgeSeconds = eventMaxAgeSeconds
        self.maxFutureSkewSeconds = maxFutureSkewSeconds
    }
}

public struct AttentionRuleDescriptor: Codable, Equatable, Sendable {
    public let id: String
    public let severity: String
    public let description: String
}

public struct AttentionDiskSample: Codable, Equatable, Sendable {
    public let label: String
    public let usedPercent: Int

    public init(label: String, usedPercent: Int) {
        self.label = label
        self.usedPercent = usedPercent
    }
}

public struct AttentionUnitSample: Codable, Equatable, Sendable {
    public let unit: String
    public let state: String

    public init(unit: String, state: String) {
        self.unit = unit
        self.state = state
    }
}

public struct AttentionComplianceSample: Codable, Equatable, Sendable {
    public let seat: String
    public let kind: String
    public let state: String

    public init(seat: String, kind: String, state: String) {
        self.seat = seat
        self.kind = kind
        self.state = state
    }
}

public struct AttentionObservationState: Codable, Equatable, Sendable {
    public let host: String
    public let placeState: String
    public let memoryUsedPercent: Int?
    public let disks: [AttentionDiskSample]
    public let units: [AttentionUnitSample]
    public let complianceCells: [AttentionComplianceSample]
    public let allWakesPaused: Bool
    public let trustAckLagSeconds: Int?

    public init(
        host: String,
        placeState: String,
        memoryUsedPercent: Int? = nil,
        disks: [AttentionDiskSample] = [],
        units: [AttentionUnitSample] = [],
        complianceCells: [AttentionComplianceSample] = [],
        allWakesPaused: Bool = false,
        trustAckLagSeconds: Int? = nil
    ) {
        self.host = host
        self.placeState = placeState
        self.memoryUsedPercent = memoryUsedPercent
        self.disks = disks
        self.units = units
        self.complianceCells = complianceCells
        self.allWakesPaused = allWakesPaused
        self.trustAckLagSeconds = trustAckLagSeconds
    }
}

public struct AttentionTransitionEvent: Codable, Equatable, Sendable {
    public let ruleId: String
    public let host: String
    public let subject: String
    public let severity: String

    public init(ruleId: String, host: String, subject: String, severity: String = "attention") {
        self.ruleId = ruleId
        self.host = host
        self.subject = subject
        self.severity = severity
    }
}

public struct AttentionGoldenTransition: Codable, Equatable, Sendable {
    public let name: String
    public let previous: AttentionObservationState?
    public let current: AttentionObservationState
    public let expected: [AttentionTransitionEvent]
}

public struct AttentionRulesContract: Codable, Equatable, Sendable {
    public static let expectedContract = "muster-attention-rules/1"
    public static let maximumContractBytes = 262_144
    public static let maximumCollectionItems = 1_024
    private static let validPlaceStates: Set<String> = ["healthy", "attention", "unavailable"]
    private static let validSeverities: Set<String> = ["attention", "warning", "critical", "info"]

    public let contract: String
    public let thresholds: AttentionRuleThresholds
    public let rules: [AttentionRuleDescriptor]
    public let goldenTransitions: [AttentionGoldenTransition]

    public static func decode(_ data: Data) throws -> AttentionRulesContract {
        guard !data.isEmpty, data.count <= maximumContractBytes else {
            throw PublishedReadingError.invalidField("contract.payload")
        }
        let parsed = try JSONDecoder().decode(AttentionRulesContract.self, from: data)
        guard parsed.contract == expectedContract else {
            throw PublishedReadingError.unsupported
        }
        try validateThresholds(parsed.thresholds)
        guard !parsed.rules.isEmpty, parsed.rules.count <= maximumCollectionItems else {
            throw PublishedReadingError.invalidField("rules")
        }
        var seenRuleIDs = Set<String>()
        for (index, rule) in parsed.rules.enumerated() {
            guard !rule.id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  seenRuleIDs.insert(rule.id).inserted else {
                throw PublishedReadingError.invalidField("rules[\(index)].id")
            }
            guard validSeverities.contains(rule.severity) else {
                throw PublishedReadingError.invalidField("rules[\(index)].severity")
            }
            guard !rule.description.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                throw PublishedReadingError.invalidField("rules[\(index)].description")
            }
        }
        guard parsed.goldenTransitions.count <= maximumCollectionItems else {
            throw PublishedReadingError.invalidField("goldenTransitions")
        }
        for (index, transition) in parsed.goldenTransitions.enumerated() {
            guard !transition.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                throw PublishedReadingError.invalidField("goldenTransitions[\(index)].name")
            }
            if let previous = transition.previous {
                try validateObservation(previous, prefix: "goldenTransitions[\(index)].previous")
            }
            try validateObservation(transition.current, prefix: "goldenTransitions[\(index)].current")
            guard transition.expected.count <= maximumCollectionItems else {
                throw PublishedReadingError.invalidField("goldenTransitions[\(index)].expected")
            }
            for (eventIndex, event) in transition.expected.enumerated() {
                guard !event.ruleId.isEmpty else {
                    throw PublishedReadingError.invalidField("goldenTransitions[\(index)].expected[\(eventIndex)].ruleId")
                }
                guard !event.host.isEmpty else {
                    throw PublishedReadingError.invalidField("goldenTransitions[\(index)].expected[\(eventIndex)].host")
                }
                guard !event.subject.isEmpty else {
                    throw PublishedReadingError.invalidField("goldenTransitions[\(index)].expected[\(eventIndex)].subject")
                }
                guard validSeverities.contains(event.severity) else {
                    throw PublishedReadingError.invalidField("goldenTransitions[\(index)].expected[\(eventIndex)].severity")
                }
            }
        }
        return parsed
    }

    private static func validateThresholds(_ thresholds: AttentionRuleThresholds) throws {
        guard (1...100).contains(thresholds.diskUsedPercent) else {
            throw PublishedReadingError.invalidField("thresholds.diskUsedPercent")
        }
        guard (1...100).contains(thresholds.memoryUsedPercent) else {
            throw PublishedReadingError.invalidField("thresholds.memoryUsedPercent")
        }
        guard (1...(86_400 * 30)).contains(thresholds.trustAckOverdueSeconds) else {
            throw PublishedReadingError.invalidField("thresholds.trustAckOverdueSeconds")
        }
        guard thresholds.eventDedupWindowSeconds >= 0 else {
            throw PublishedReadingError.invalidField("thresholds.eventDedupWindowSeconds")
        }
        guard thresholds.eventMaxAgeSeconds >= 0 else {
            throw PublishedReadingError.invalidField("thresholds.eventMaxAgeSeconds")
        }
        guard thresholds.maxFutureSkewSeconds >= 0 else {
            throw PublishedReadingError.invalidField("thresholds.maxFutureSkewSeconds")
        }
    }

    private static func validateObservation(_ state: AttentionObservationState, prefix: String) throws {
        guard !state.host.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw PublishedReadingError.invalidField("\(prefix).host")
        }
        guard validPlaceStates.contains(state.placeState) else {
            throw PublishedReadingError.invalidField("\(prefix).placeState")
        }
        if let memory = state.memoryUsedPercent, !(0...100).contains(memory) {
            throw PublishedReadingError.invalidField("\(prefix).memoryUsedPercent")
        }
        guard state.disks.count <= maximumCollectionItems else {
            throw PublishedReadingError.invalidField("\(prefix).disks")
        }
        for (index, disk) in state.disks.enumerated() {
            guard !disk.label.isEmpty else {
                throw PublishedReadingError.invalidField("\(prefix).disks[\(index)].label")
            }
            guard (0...100).contains(disk.usedPercent) else {
                throw PublishedReadingError.invalidField("\(prefix).disks[\(index)].usedPercent")
            }
        }
        guard state.units.count <= maximumCollectionItems else {
            throw PublishedReadingError.invalidField("\(prefix).units")
        }
        for (index, unit) in state.units.enumerated() {
            guard !unit.unit.isEmpty else {
                throw PublishedReadingError.invalidField("\(prefix).units[\(index)].unit")
            }
            guard !unit.state.isEmpty else {
                throw PublishedReadingError.invalidField("\(prefix).units[\(index)].state")
            }
        }
        guard state.complianceCells.count <= maximumCollectionItems else {
            throw PublishedReadingError.invalidField("\(prefix).complianceCells")
        }
        for (index, cell) in state.complianceCells.enumerated() {
            guard !cell.seat.isEmpty else {
                throw PublishedReadingError.invalidField("\(prefix).complianceCells[\(index)].seat")
            }
            guard !cell.kind.isEmpty else {
                throw PublishedReadingError.invalidField("\(prefix).complianceCells[\(index)].kind")
            }
            guard !cell.state.isEmpty else {
                throw PublishedReadingError.invalidField("\(prefix).complianceCells[\(index)].state")
            }
        }
        if let lag = state.trustAckLagSeconds, lag < 0 {
            throw PublishedReadingError.invalidField("\(prefix).trustAckLagSeconds")
        }
    }
}

/// Pure edge-triggered evaluator shared by specification with `scripts/muster_agent/attention_rules.py`.
public enum AttentionRulesEvaluator {

    private static let redComplianceStates: Set<String> = ["drift", "missing"]

    public static func evaluate(
        previous: AttentionObservationState?,
        current: AttentionObservationState,
        thresholds: AttentionRuleThresholds = .standard
    ) -> [AttentionTransitionEvent] {
        var events = [AttentionTransitionEvent]()

        // 1. Place turning from healthy to attention or unavailable.
        if let prev = previous, prev.placeState == "healthy",
           current.placeState == "attention" || current.placeState == "unavailable" {
            events.append(AttentionTransitionEvent(
                ruleId: "place_degraded",
                host: current.host,
                subject: current.host
            ))
        }

        // 2. Compliance cell turning red (`drift` or `missing`).
        let previousCells = Dictionary(
            (previous?.complianceCells ?? []).map { ("\($0.seat):\($0.kind)", $0.state) },
            uniquingKeysWith: { _, latest in latest }
        )
        let newlyRedCells = current.complianceCells
            .filter { cell in
                redComplianceStates.contains(cell.state)
                    && !redComplianceStates.contains(previousCells["\(cell.seat):\(cell.kind)"] ?? "")
            }
            .map { "\($0.seat):\($0.kind)" }
            .sorted()
        var seenCells = Set<String>()
        for subject in newlyRedCells where seenCells.insert(subject).inserted {
            events.append(AttentionTransitionEvent(
                ruleId: "compliance_cell_red",
                host: current.host,
                subject: subject
            ))
        }

        // 3. Server unit entering `failed`.
        let previousUnits = Dictionary(
            (previous?.units ?? []).map { ($0.unit, $0.state) },
            uniquingKeysWith: { _, latest in latest }
        )
        let newlyFailedUnits = current.units
            .filter { $0.state == "failed" && previousUnits[$0.unit] != "failed" }
            .map(\.unit)
            .sorted()
        var seenUnits = Set<String>()
        for unit in newlyFailedUnits where seenUnits.insert(unit).inserted {
            events.append(AttentionTransitionEvent(
                ruleId: "server_unit_failed",
                host: current.host,
                subject: unit
            ))
        }

        // 4. Labelled disk crossing at or above `diskUsedPercent`.
        let previousDisks = Dictionary(
            (previous?.disks ?? []).map { ($0.label, $0.usedPercent) },
            uniquingKeysWith: { _, latest in latest }
        )
        let crossedDisks = current.disks
            .filter { disk in
                let prevUsed = previousDisks[disk.label] ?? 0
                return disk.usedPercent >= thresholds.diskUsedPercent
                    && prevUsed < thresholds.diskUsedPercent
            }
            .map(\.label)
            .sorted()
        var seenDisks = Set<String>()
        for diskLabel in crossedDisks where seenDisks.insert(diskLabel).inserted {
            events.append(AttentionTransitionEvent(
                ruleId: "disk_high",
                host: current.host,
                subject: diskLabel
            ))
        }

        // 5. Host memory crossing at or above `memoryUsedPercent`.
        if let currentMem = current.memoryUsedPercent,
           currentMem >= thresholds.memoryUsedPercent,
           (previous?.memoryUsedPercent ?? 0) < thresholds.memoryUsedPercent {
            events.append(AttentionTransitionEvent(
                ruleId: "memory_high",
                host: current.host,
                subject: current.host
            ))
        }

        // 6. All seat wakes transitioning to paused.
        if current.allWakesPaused && !(previous?.allWakesPaused ?? false) {
            events.append(AttentionTransitionEvent(
                ruleId: "all_wakes_paused",
                host: current.host,
                subject: "wakes"
            ))
        }

        // 7. Trust-list acknowledgement lag crossing `trustAckOverdueSeconds`.
        if let currentLag = current.trustAckLagSeconds,
           currentLag >= thresholds.trustAckOverdueSeconds,
           (previous?.trustAckLagSeconds ?? 0) < thresholds.trustAckOverdueSeconds {
            events.append(AttentionTransitionEvent(
                ruleId: "trust_ack_overdue",
                host: current.host,
                subject: "trust-list"
            ))
        }

        return events
    }
}

/// Drops attention events whose `eventId` was seen within the deduplication window (24h)
/// or whose `createdAt` is older than `eventMaxAgeSeconds` (15m) or past future clock skew.
public struct AttentionEventDeduplicator: Codable, Equatable, Sendable {

    public let thresholds: AttentionRuleThresholds
    private var seenEventTimes: [String: TimeInterval]

    public init(
        thresholds: AttentionRuleThresholds = .standard,
        seenEventTimes: [String: TimeInterval] = [:]
    ) {
        self.thresholds = thresholds
        self.seenEventTimes = seenEventTimes
    }

    public enum Decision: Equatable, Sendable {
        case accepted
        case duplicate
        case expired
        case futureDated
        case invalidEventId
    }

    public mutating func admit(eventId: String, createdAt: Date, now: Date) -> Decision {
        guard Self.isValid128BitHex(eventId) else { return .invalidEventId }
        prune(now: now)
        let age = now.timeIntervalSince(createdAt)
        if age < -TimeInterval(thresholds.maxFutureSkewSeconds) {
            return .futureDated
        }
        if age > TimeInterval(thresholds.eventMaxAgeSeconds) {
            return .expired
        }
        if seenEventTimes[eventId] != nil {
            return .duplicate
        }
        seenEventTimes[eventId] = now.timeIntervalSince1970
        return .accepted
    }

    public mutating func prune(now: Date) {
        let cutoff = now.timeIntervalSince1970 - TimeInterval(thresholds.eventDedupWindowSeconds)
        seenEventTimes = seenEventTimes.filter { $0.value > cutoff }
    }

    private static func isValid128BitHex(_ id: String) -> Bool {
        let bytes = Array(id.utf8)
        guard bytes.count == 32 else { return false }
        return bytes.allSatisfy { byte in
            (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                || (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "f"))
        }
    }
}
