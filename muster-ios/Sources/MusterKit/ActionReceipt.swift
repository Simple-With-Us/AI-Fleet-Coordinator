import Foundation

/// Local correlation values from the request and its reviewed plan. Approval credentials
/// and plan contents stay out of history.
public struct ActionReceiptBinding: Codable, Equatable, Sendable {
    public let id: String
    public let offerID: String
    public let host: String
    public let planHash: String

    public init(id: String, offerID: String, host: String, planHash: String) {
        self.id = id
        self.offerID = offerID
        self.host = host
        self.planHash = planHash
    }
}

/// A host transport constructs this only after checking the signature and the full
/// approval binding. The receipt also checks its local binding.
public struct VerifiedActionResult: Equatable, Sendable {
    public let binding: ActionReceiptBinding
    public let outcome: ActionReceipt.Outcome
    public let reportedAt: Date

    public init(binding: ActionReceiptBinding, outcome: ActionReceipt.Outcome, reportedAt: Date) {
        self.binding = binding
        self.outcome = outcome
        self.reportedAt = reportedAt
    }
}

/// A separate read of the subject. It says what was seen and cannot settle whether
/// an action ran. A host reading must pass verification before use here.
public struct ActionObservation: Codable, Equatable, Sendable {
    public enum State: String, Codable, Equatable, Sendable {
        case running
        case stopped
        case needsAttention

        public var title: String {
            switch self {
            case .running: return "Running"
            case .stopped: return "Stopped"
            case .needsAttention: return "Needs Attention"
            }
        }
    }

    public let receiptID: String
    public let host: String
    public let subjectID: String
    public let generation: String
    public let observedAt: Date
    public let state: State

    public init(
        receiptID: String, host: String, subjectID: String, generation: String, observedAt: Date, state: State
    ) {
        self.receiptID = receiptID
        self.host = host
        self.subjectID = subjectID
        self.generation = generation
        self.observedAt = observedAt
        self.state = state
    }
}

public struct ActionReceipt: Codable, Equatable, Identifiable, Sendable {
    public enum Source: String, Codable, Equatable, Sendable {
        case fixture
        case host

        public var title: String {
            switch self {
            case .fixture: return "Fixture"
            case .host: return "Host"
            }
        }
    }

    public enum FixtureRetention: String, Codable, Equatable, Sendable {
        case recentHistory
    }

    public enum Outcome: String, Codable, Equatable, Sendable {
        case inFlight
        case submitted
        case unknown
        case completed
        case refused
        case failed

        public var title: String {
            switch self {
            case .inFlight: return "In Flight"
            case .submitted: return "Submitted"
            case .unknown: return "Outcome Unknown"
            case .completed: return "Completed"
            case .refused: return "Refused"
            case .failed: return "Failed"
            }
        }

        public var isPending: Bool {
            switch self {
            case .inFlight, .submitted, .unknown: return true
            case .completed, .refused, .failed: return false
            }
        }
    }

    public let binding: ActionReceiptBinding
    public let title: String
    public let subjectID: String
    /// Older archives only contain the stable subject ID.
    public let target: String?
    public let scope: String?
    public let source: Source
    public let createdAt: Date
    /// A receipt without an explicit policy is retained, including receipts from older archives.
    public let fixtureRetention: FixtureRetention?
    public private(set) var outcome: Outcome
    public private(set) var reportedResultAt: Date?
    public private(set) var observation: ActionObservation?

    public var id: String { binding.id }
    public var offerID: String { binding.offerID }
    public var isPending: Bool { outcome.isPending }
    public var statusLabel: String { outcome.title }

    public init(
        binding: ActionReceiptBinding, title: String, subjectID: String, source: Source, createdAt: Date,
        fixtureRetention: FixtureRetention? = nil, target: String? = nil, scope: String? = nil
    ) {
        self.binding = binding
        self.title = title
        self.subjectID = subjectID
        self.target = target
        self.scope = scope
        self.source = source
        self.createdAt = createdAt
        self.fixtureRetention = source == .fixture ? fixtureRetention : nil
        outcome = .inFlight
    }

    /// The result is unconfirmed. This local transition preserves a prior acknowledgement time.
    public mutating func markOutcomeUnknown() {
        guard outcome == .inFlight || outcome == .submitted else { return }
        outcome = .unknown
    }

    @discardableResult
    public mutating func recordVerifiedResult(_ result: VerifiedActionResult) -> Bool {
        guard source == .host, result.binding == binding else { return false }
        return record(result.outcome, at: result.reportedAt)
    }

    @discardableResult
    public mutating func recordFixtureOutcome(_ outcome: Outcome, at date: Date) -> Bool {
        guard source == .fixture else { return false }
        return record(outcome, at: date)
    }

    @discardableResult
    public mutating func recordObservation(_ reading: ActionObservation, source: Source) -> Bool {
        guard source == self.source, reading.receiptID == id, reading.host == binding.host,
              reading.subjectID == subjectID, !reading.generation.isEmpty,
              reading.observedAt > createdAt else { return false }
        if let observation {
            guard reading.generation != observation.generation, reading.observedAt > observation.observedAt else {
                return false
            }
        }
        observation = reading
        return true
    }

    public func matches(_ query: String) -> Bool {
        let terms = query.split(whereSeparator: \.isWhitespace)
        let searchable = [title, offerID, subjectID, target ?? "", scope ?? "", binding.host, statusLabel, source.title]
        return terms.allSatisfy { term in
            searchable.contains { $0.localizedStandardContains(String(term)) }
        }
    }

    private mutating func record(_ newOutcome: Outcome, at date: Date) -> Bool {
        guard outcome.isPending, newOutcome != .inFlight, date >= createdAt else { return false }
        if let reportedResultAt {
            // The synchronous sample executor may submit and complete within one clock tick.
            let simultaneousFixtureCompletion = source == .fixture && outcome == .submitted
                && newOutcome == .completed && date == reportedResultAt
            guard date > reportedResultAt || simultaneousFixtureCompletion else { return false }
        }
        outcome = newOutcome
        reportedResultAt = date
        return true
    }
}
