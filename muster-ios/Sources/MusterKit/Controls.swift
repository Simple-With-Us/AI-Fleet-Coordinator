import Foundation

/// What the phone may do with one control.
///
/// Live machine changes are not in this type.  A paired fixture may apply the same
/// words to its own sample.  A disconnected phone refuses every plan.
public enum ControlClass: Equatable, Sendable {
    /// One tap.  Asks a host to read again.  Does not change a machine.
    case readRequest
    /// Face ID, and the text is not stored after the sheet closes.
    case sensitiveRead
    /// Face ID.  Stop and Redeploy also need a second tap.
    case serverChange
    /// Face ID.  pm2 and allowlisted LaunchAgents only.
    case macChange
    /// Face ID.  Pause Wakes, Resume, and numeric caps.
    case listenerChange
    /// Shown, and cannot run.  `reason` is the sentence the phone displays.
    case notRemote(reason: String)
}

public struct ControlOffer: Equatable, Sendable, Identifiable {
    public let id: String
    public let title: String
    public let place: String
    public let risk: String
    public let kind: ControlClass

    public var needsSecondTap: Bool {
        switch kind {
        case .serverChange:
            return id.hasSuffix("/stop") || id.hasPrefix("redeploy/")
        case .readRequest, .sensitiveRead, .macChange, .listenerChange, .notRemote:
            return false
        }
    }

    public var canRun: Bool {
        if case .notRemote = kind { return false }
        return true
    }

    public init(id: String, title: String, place: String, risk: String, kind: ControlClass) {
        self.id = id
        self.title = title
        self.place = place
        self.risk = risk
        self.kind = kind
    }
}

/// The closed list of offer ids the phone understands.
///
/// An id outside this list is not remote.  Hog Hunter, knobs, bearers, compliance
/// fixes, Test Wake, Pin, and Clear History are not remote even when the words match
/// a verb the Mac has.  A published row the allowlist does not name says so with a
/// reason-only id (`unlisted/…`, `direct-route/…`), which is never runnable either.
public enum ControlPolicy {
    public static let hogHunterReason = "Hog Hunter stays read-only on the phone."
    public static let knobReason = "Knob writes stay off the phone until that decision is made."
    public static let bearerReason = "Mint, Rotate, and Revoke stay on the Mac.\u{00A0} A new value is shown once and is not stored."
    public static let gridReason = "A compliance fix stays on the Mac, behind the Mac's own approval."
    public static let testWakeReason = "Test Wake stays on the Mac."
    public static let clearHistoryReason = "Clear History stays on the Mac."
    public static let settingsReason = "These settings stay on the Mac.\u{00A0} The phone can read them."
    public static let loginItemReason = "Login items are not on the phone."
    public static let unlistedAgentReason = "This agent is not on the allowlist the phone reads.\u{00A0} It stays on the Mac."
    public static let unlistedServiceReason = "This service is not a pm2 application the allowlist names.\u{00A0} It stays on the Mac."
    public static let directRouteReason = "BotFleet Server's direct route stays on the Mac."
    public static let unknownReason = "This action is not on the phone."

    /// True when a control's target names Hog Hunter, whatever row the control sits on.
    ///
    /// A published Background Agents row carries the LaunchAgent's label, so its control id
    /// names the label and not the fixture's short row id.  Hog Hunter stays read-only on
    /// the phone whichever of the two an id uses.
    public static func namesHogHunter(_ target: String) -> Bool {
        let lowered = target.lowercased()
        return lowered.contains("hog-hunter") || lowered.contains("hoghunter")
    }

    public static func classify(_ id: String) -> ControlClass {
        if id.hasPrefix("agent/hog-hunter/") { return .notRemote(reason: hogHunterReason) }
        if id.hasPrefix("unlisted/agent/") { return .notRemote(reason: unlistedAgentReason) }
        if id.hasPrefix("unlisted/service/") { return .notRemote(reason: unlistedServiceReason) }
        if id.hasPrefix("direct-route/") { return .notRemote(reason: directRouteReason) }
        if id.hasPrefix("knob/") { return .notRemote(reason: knobReason) }
        if id.hasPrefix("bearer/") { return .notRemote(reason: bearerReason) }
        if id.hasPrefix("grid/") { return .notRemote(reason: gridReason) }
        if id.hasPrefix("test-wake/") { return .notRemote(reason: testWakeReason) }
        if id == "history/clear" { return .notRemote(reason: clearHistoryReason) }
        if id.hasPrefix("settings/") { return .notRemote(reason: settingsReason) }
        if id.hasPrefix("login-item/") { return .notRemote(reason: loginItemReason) }
        if [
            "refresh-cheap", "refresh-server", "refresh-server-copy", "refresh-fleet-view",
            "refresh-seats", "refresh-controls", "refresh-recall",
        ].contains(id) {
            return .readRequest
        }
        if ["listener/pause-wakes", "listener/resume"].contains(id) { return .listenerChange }
        let parts = id.split(separator: "/", omittingEmptySubsequences: false)
        guard parts.count >= 2, !parts[1].isEmpty,
              parts[1].allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || "-_.".contains($0)) }),
              parts[1] != ".", parts[1] != ".." else { return .notRemote(reason: unknownReason) }
        if id == "resource/cpu-weight" || (parts.count == 2 && ["redeploy", "update"].contains(parts[0])) {
            return .serverChange
        }
        if parts.count == 3 {
            if parts[0] == "unit", parts[2] == "logs" { return .sensitiveRead }
            if ["start", "stop", "restart"].contains(parts[2]) {
                if parts[0] == "unit" { return .serverChange }
                if parts[0] == "service" { return .macChange }
                if parts[0] == "agent" {
                    if namesHogHunter(String(parts[1])) { return .notRemote(reason: hogHunterReason) }
                    return .macChange
                }
            }
        }
        return .notRemote(reason: unknownReason)
    }

    public static func offer(id: String, title: String, place: String, risk: String) -> ControlOffer {
        ControlOffer(id: id, title: title, place: place, risk: risk, kind: classify(id))
    }
}

public struct ActionPlan: Equatable, Identifiable, Sendable {
    public var id: String { offerID + planHash }
    public let offerID: String
    public let title: String
    public let place: String
    public let host: String
    public let steps: [String]
    public let planHash: String
    public let risk: String
    public let needsSecondTap: Bool
    public let cpuWeight: Int?
    /// Stable reading key for observations, independent of the approved display name.
    public let subjectID: String
    public let target: String
    public let scope: String?
    public let currentValue: String?
    public let appliesTo: String?

    public init(
        offerID: String, title: String, place: String, host: String, steps: [String],
        planHash: String, risk: String, needsSecondTap: Bool, cpuWeight: Int? = nil,
        target: String? = nil, scope: String? = nil, currentValue: String? = nil, appliesTo: String? = nil,
        subjectID: String? = nil
    ) {
        self.offerID = offerID
        self.title = title
        self.place = place
        self.host = host
        self.steps = steps
        self.planHash = planHash
        self.risk = risk
        self.needsSecondTap = needsSecondTap
        self.cpuWeight = cpuWeight
        self.subjectID = subjectID ?? offerID
        self.target = target ?? offerID
        self.scope = scope
        self.currentValue = currentValue
        self.appliesTo = appliesTo
    }
}

public struct Approval: Equatable, Sendable {
    public let offerID: String
    public let planHash: String
    public let host: String
    public let nonce: String
    public let deviceID: String

    public init(offerID: String, planHash: String, host: String, nonce: String, deviceID: String) {
        self.offerID = offerID
        self.planHash = planHash
        self.host = host
        self.nonce = nonce
        self.deviceID = deviceID
    }
}

public struct PlanRefusal: Error, Equatable, Sendable {
    public let message: String

    public init(_ message: String) {
        self.message = message
    }
}

public enum ApplyOutcome: Equatable, Sendable {
    case applied(summary: String, ephemeral: String?)
    case refused(String)
    case notKnown
}

public enum CompanionEngine {
    public static let noBridge = "No paired bridge.\u{00A0} Nothing ran."
    public static let oneAtATime = "One action at a time.\u{00A0} Nothing new ran."

    public static func plan(
        offer: ControlOffer,
        snapshot: CompanionSnapshot,
        inFlight: Bool,
        cpuWeight: Int? = nil
    ) -> Result<ActionPlan, PlanRefusal> {
        guard snapshot.connection == .fixture else { return .failure(PlanRefusal(noBridge)) }
        guard !inFlight else { return .failure(PlanRefusal(oneAtATime)) }
        guard offer.canRun else {
            if case .notRemote(let reason) = offer.kind { return .failure(PlanRefusal(reason)) }
            return .failure(PlanRefusal("This action is not on the phone.\u{00A0} Nothing ran."))
        }
        guard offer.kind == ControlPolicy.classify(offer.id) else {
            return .failure(PlanRefusal("This action is not on the phone.\u{00A0} Nothing ran."))
        }
        guard snapshot.allOffers.filter({ $0.id == offer.id }) == [offer] else {
            return .failure(PlanRefusal("This control changed.  Review the current reading."))
        }
        if offer.id == "resource/cpu-weight" {
            guard let cpuWeight, (1...10_000).contains(cpuWeight) else {
                return .failure(PlanRefusal("Choose a CPU weight between 1 and 10,000."))
            }
        } else if cpuWeight != nil {
            return .failure(PlanRefusal("This control does not accept a CPU weight."))
        }
        let host = hostName(for: offer)
        let targets = PhoneDestination.allCases.flatMap { snapshot.rows(for: $0) }
            .filter { $0.controls.contains(offer) }
        var steps = [String]()
        var context = [offer.title, offer.place, offer.risk]
        var target = offer.id
        var scope: String?
        var current: String?
        var appliesTo: String?
        if let row = targets.first {
            guard targets.count == 1, row.mayOffer(offer, at: Date()),
                  matchesTarget(offer, row: row, snapshot: snapshot) else {
                return .failure(PlanRefusal("The action is no longer available.  Check the current reading."))
            }
            // Only a systemd verb can address a Unit. A resource's unit of measure
            // is evidence, never its target. The UI never parses formatted steps.
            func evidence(_ label: String) -> String? {
                row.evidence.first { $0.label == label }?.value
            }
            target = offer.id.hasPrefix("unit/") ? (evidence("Unit") ?? row.title) : row.title
            scope = evidence("Scope")
            if offer.kind == .listenerChange {
                target = "Operator"
                if offer.id == "listener/resume" { scope = "All paused Operator work" }
            }
            if cpuWeight != nil {
                current = row.detail
                appliesTo = evidence("Applies to")
            }
            steps.append("\(row.title) • \(row.detail)")
            steps += row.evidence.compactMap { field in
                if offer.id == "listener/resume" && ["Scope", "Unaffected"].contains(field.label) { return nil }
                return "\(field.label) • \(field.value)"
            }
            context += [target, scope ?? "", current ?? "", appliesTo ?? ""]
            context += [row.id, row.source, row.state.rawValue, row.observation?.generation ?? "",
                        row.recovery?.rawValue ?? "", String(snapshot.operatorPaused)]
        } else if !snapshot.overviewOffers.contains(offer) {
            return .failure(PlanRefusal("No matching target was found."))
        }
        if let cpuWeight { steps.append("New CPU weight • \(cpuWeight)") }
        steps.append("Only the sample changes.  No machine will be contacted.")
        // This is a deterministic fixture comparison, never an authorization signature.
        let binding = (context + steps).map { "\($0.utf8.count):\($0)" }.joined()
        let hash = fixtureHash(offerID: offer.id, host: host, title: binding)
        return .success(ActionPlan(
            offerID: offer.id,
            title: cpuWeight.map { "Set CPU Weight to \($0)" } ?? offer.title,
            place: offer.place,
            host: host,
            steps: steps,
            planHash: hash,
            risk: offer.risk,
            needsSecondTap: offer.needsSecondTap, cpuWeight: cpuWeight,
            target: target, scope: scope, currentValue: current, appliesTo: appliesTo,
            subjectID: targets.first?.id
        ))
    }

    public static func apply(
        approval: Approval,
        plan: ActionPlan,
        snapshot: CompanionSnapshot,
        spent: inout Set<String>
    ) -> (CompanionSnapshot, ApplyOutcome) {
        var next = snapshot
        let outcome = applyReviewedPlan(approval: approval, plan: plan, snapshot: &next, spent: &spent)
        let id: String
        let detail: String
        let state: ReadingState
        switch outcome {
        case .applied(let summary, _):
            // Activity matches this mirror to the receipt carrying the original nonce.
            id = "audit-\(approval.nonce)"
            detail = summary
            state = .healthy
        case .refused(let reason):
            // A replay can reuse the receipt's nonce. Its audit attempt has its own identity.
            id = "fixture-attempt-\(UUID().uuidString)"
            detail = reason
            state = .attention
        case .notKnown:
            id = "fixture-attempt-\(UUID().uuidString)"
            detail = "The action outcome is unknown."
            state = .unavailable
        }
        next.history.insert(AuditRow(
            id: id, title: plan.title, detail: detail, state: state, when: "Just now"
        ), at: 0)
        return (next, outcome)
    }

    private static func applyReviewedPlan(
        approval: Approval, plan: ActionPlan, snapshot: inout CompanionSnapshot, spent: inout Set<String>
    ) -> ApplyOutcome {
        guard snapshot.connection == .fixture else {
            return .refused(noBridge)
        }
        guard approval.offerID == plan.offerID, approval.planHash == plan.planHash, approval.host == plan.host else {
            return .refused("The approval does not match this plan.\u{00A0} Nothing ran.")
        }
        guard !approval.nonce.isEmpty, !approval.deviceID.isEmpty else {
            return .refused("The approval is incomplete.\u{00A0} Nothing ran.")
        }
        guard !spent.contains(approval.nonce) else {
            return .refused("This approval was already used.\u{00A0} Nothing ran.")
        }
        let kind = ControlPolicy.classify(plan.offerID)
        if case .notRemote(let reason) = kind {
            return .refused(reason)
        }
        guard let current = snapshot.allOffers.first(where: { $0.id == plan.offerID }),
              case .success(let proposed) = Self.plan(offer: current, snapshot: snapshot, inFlight: false, cpuWeight: plan.cpuWeight),
              proposed == plan else {
            return .refused("The target or plan changed.  Review it again.")
        }
        spent.insert(approval.nonce)
        let outcome = mutate(&snapshot, offerID: plan.offerID, kind: kind, cpuWeight: plan.cpuWeight)
        snapshot.inFlightTitle = nil
        return outcome
    }

    public static func fixtureHash(offerID: String, host: String, title: String) -> String {
        let raw = "fixture-plan/1\n\(host)\n\(offerID)\n\(title)"
        var hash: UInt64 = 14695981039346656037
        for byte in raw.utf8 {
            hash ^= UInt64(byte)
            hash &*= 1099511628211
        }
        return String(format: "fixture-%016llx", hash)
    }

    private static func matchesTarget(
        _ offer: ControlOffer, row: ReadingRow, snapshot: CompanionSnapshot
    ) -> Bool {
        let parts = offer.id.split(separator: "/")
        switch offer.kind {
        case .readRequest: return true
        case .listenerChange:
            return row.id == "op-pause" && snapshot.operatorPaused == (offer.id == "listener/resume")
        case .macChange, .serverChange, .sensitiveRead:
            guard parts.count > 1 else { return false }
            let expected = (parts.first == "resource" ? "resource-" : "") + String(parts[1])
            let candidates = PhoneDestination.allCases.flatMap { snapshot.rows(for: $0) }
            return row.id == expected && candidates.filter { $0.id == expected }.count == 1
        case .notRemote: return false
        }
    }

    private static func hostName(for offer: ControlOffer) -> String {
        switch offer.kind {
        case .serverChange, .sensitiveRead, .listenerChange:
            return "server"
        case .readRequest: return offer.id == "refresh-server" ? "server" : "mac"
        case .macChange: return "mac"
        case .notRemote:
            return "none"
        }
    }

    private static func mutate(
        _ snapshot: inout CompanionSnapshot, offerID: String, kind: ControlClass, cpuWeight: Int?
    ) -> ApplyOutcome {
        if offerID.hasPrefix("refresh-") {
            let now = Date()
            let generation = "sample-\(UUID().uuidString)"
            func refresh(_ rows: inout [ReadingRow]) {
                for index in rows.indices where rows[index].recovery == nil {
                    guard let prior = rows[index].observation else { continue }
                    rows[index].observation = ObservationStamp(
                        collectedAt: now, validFor: prior.validFor, generation: generation
                    )
                }
            }
            switch offerID {
            case "refresh-cheap":
                refresh(&snapshot.services)
                refresh(&snapshot.agents)
                refresh(&snapshot.grid)
                refresh(&snapshot.knobs)
            case "refresh-server":
                refresh(&snapshot.units)
                refresh(&snapshot.resources)
                refresh(&snapshot.updates)
                refresh(&snapshot.operatorRows)
            case "refresh-seats": refresh(&snapshot.seats)
            case "refresh-fleet-view": refresh(&snapshot.apps)
            default: break
            }
            snapshot.refreshedNote = "Fixture refresh.\u{00A0} No machine was contacted."
            return .applied(summary: "The fixture refreshed its sample.\u{00A0} No machine was contacted.", ephemeral: nil)
        }
        if offerID.hasSuffix("/logs") {
            let name = offerID.split(separator: "/").dropFirst().first.map(String.init) ?? "unit"
            let text = "Fixture log for \(name).\u{00A0} These lines are not saved."
            return .applied(summary: "Logs were shown once and not saved.", ephemeral: text)
        }
        if offerID.hasPrefix("listener/") {
            let paused = offerID.hasSuffix("pause-wakes")
            snapshot.operatorPaused = paused
            if let index = snapshot.operatorRows.firstIndex(where: { $0.id == "op-pause" }) {
                snapshot.operatorRows[index].detail = paused ? "Wake delivery paused" : "Not paused"
                snapshot.operatorRows[index].state = paused ? .attention : .healthy
            }
            let summary = paused ? "Wakes are paused in the fixture." : "Wakes are resumed in the fixture."
            return .applied(summary: summary + "\u{00A0} The Operator was not contacted.", ephemeral: nil)
        }
        if offerID.hasPrefix("resource/"), let cpuWeight {
            let field = offerID.split(separator: "/").dropFirst().first.map(String.init) ?? "field"
            snapshot.touch(id: "resource-\(field)", state: .healthy, detail: "Fixture value \(cpuWeight)")
            return .applied(summary: "The fixture updated \(field).\u{00A0} The server was not contacted.", ephemeral: nil)
        }
        if offerID.hasPrefix("update/") {
            return .applied(summary: "The fixture marked the update as run.\u{00A0} The server was not contacted.", ephemeral: nil)
        }
        if offerID.hasPrefix("redeploy/") {
            return .applied(summary: "The fixture marked a redeploy.\u{00A0} No application was redeployed.", ephemeral: nil)
        }
        let state: ReadingState = offerID.hasSuffix("/stop") ? .unavailable : .healthy
        let target = offerID.split(separator: "/").dropFirst().first.map(String.init) ?? offerID
        snapshot.touch(id: target, state: state, detail: state == .unavailable ? "Stopped in the fixture" : "Running in the fixture")
        let verb = offerID.split(separator: "/").last.map(String.init) ?? "changed"
        switch kind {
        case .macChange:
            return .applied(summary: "The fixture \(verb) \(target).\u{00A0} The Mac was not contacted.", ephemeral: nil)
        case .serverChange:
            return .applied(summary: "The fixture \(verb) \(target).\u{00A0} The server was not contacted.", ephemeral: nil)
        case .readRequest, .sensitiveRead, .listenerChange, .notRemote:
            return .applied(summary: "The fixture recorded \(offerID).", ephemeral: nil)
        }
    }
}
