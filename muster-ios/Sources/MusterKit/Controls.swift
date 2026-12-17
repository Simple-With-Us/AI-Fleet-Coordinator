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
/// a verb the Mac has.
public enum ControlPolicy {
    public static let hogHunterReason = "Hog Hunter stays read-only on the phone."
    public static let knobReason = "Knob writes stay off the phone until that decision is made."
    public static let bearerReason = "Mint, Rotate, and Revoke stay on the Mac.\u{00A0} A new value is shown once and is not stored."
    public static let gridReason = "A compliance fix stays on the Mac, behind the Mac's own approval."
    public static let testWakeReason = "Test Wake stays on the Mac."
    public static let clearHistoryReason = "Clear History stays on the Mac."
    public static let settingsReason = "These settings stay on the Mac.\u{00A0} The phone can read them."
    public static let loginItemReason = "Login items are not on the phone."
    public static let unknownReason = "This action is not on the phone."

    public static func classify(_ id: String) -> ControlClass {
        if id.hasPrefix("agent/hog-hunter/") { return .notRemote(reason: hogHunterReason) }
        if id.hasPrefix("knob/") { return .notRemote(reason: knobReason) }
        if id.hasPrefix("bearer/") { return .notRemote(reason: bearerReason) }
        if id.hasPrefix("grid/") { return .notRemote(reason: gridReason) }
        if id.hasPrefix("test-wake/") { return .notRemote(reason: testWakeReason) }
        if id == "history/clear" { return .notRemote(reason: clearHistoryReason) }
        if id.hasPrefix("settings/") { return .notRemote(reason: settingsReason) }
        if id.hasPrefix("login-item/") { return .notRemote(reason: loginItemReason) }
        if id.hasPrefix("refresh-") { return .readRequest }
        if id.hasSuffix("/logs") { return .sensitiveRead }
        if id.hasPrefix("listener/") { return .listenerChange }
        if id.hasPrefix("service/") || id.hasPrefix("agent/") { return .macChange }
        if id.hasPrefix("unit/") || id.hasPrefix("redeploy/") || id.hasPrefix("update/") || id.hasPrefix("resource/") {
            return .serverChange
        }
        return .notRemote(reason: unknownReason)
    }

    public static func offer(id: String, title: String, place: String, risk: String) -> ControlOffer {
        ControlOffer(id: id, title: title, place: place, risk: risk, kind: classify(id))
    }
}

public struct ActionPlan: Equatable, Sendable {
    public let offerID: String
    public let title: String
    public let place: String
    public let host: String
    public let steps: [String]
    public let planHash: String
    public let risk: String
    public let needsSecondTap: Bool

    public init(
        offerID: String, title: String, place: String, host: String, steps: [String],
        planHash: String, risk: String, needsSecondTap: Bool
    ) {
        self.offerID = offerID
        self.title = title
        self.place = place
        self.host = host
        self.steps = steps
        self.planHash = planHash
        self.risk = risk
        self.needsSecondTap = needsSecondTap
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
        inFlight: Bool
    ) -> Result<ActionPlan, PlanRefusal> {
        guard snapshot.connection != .disconnected else { return .failure(PlanRefusal(noBridge)) }
        guard !inFlight else { return .failure(PlanRefusal(oneAtATime)) }
        guard offer.canRun else {
            if case .notRemote(let reason) = offer.kind { return .failure(PlanRefusal(reason)) }
            return .failure(PlanRefusal("This action is not on the phone.\u{00A0} Nothing ran."))
        }
        guard offer.kind == ControlPolicy.classify(offer.id) else {
            return .failure(PlanRefusal("This action is not on the phone.\u{00A0} Nothing ran."))
        }
        let host = hostName(for: offer)
        let steps = [
            "The paired host made this plan.",
            "The phone approves this plan hash and no other.",
            "A fixture host changes only its sample.\u{00A0} It does not contact the Mac or the server.",
        ]
        let hash = fixtureHash(offerID: offer.id, host: host, title: offer.title)
        return .success(ActionPlan(
            offerID: offer.id,
            title: offer.title,
            place: offer.place,
            host: host,
            steps: steps,
            planHash: hash,
            risk: offer.risk,
            needsSecondTap: offer.needsSecondTap
        ))
    }

    public static func apply(
        approval: Approval,
        plan: ActionPlan,
        snapshot: CompanionSnapshot,
        spent: inout Set<String>
    ) -> (CompanionSnapshot, ApplyOutcome) {
        guard snapshot.connection != .disconnected else {
            return (snapshot, .refused(noBridge))
        }
        guard approval.offerID == plan.offerID, approval.planHash == plan.planHash, approval.host == plan.host else {
            return (snapshot, .refused("The approval does not match this plan.\u{00A0} Nothing ran."))
        }
        guard !approval.nonce.isEmpty, !approval.deviceID.isEmpty else {
            return (snapshot, .refused("The approval is incomplete.\u{00A0} Nothing ran."))
        }
        guard !spent.contains(approval.nonce) else {
            return (snapshot, .refused("This approval was already used.\u{00A0} Nothing ran."))
        }
        let kind = ControlPolicy.classify(plan.offerID)
        if case .notRemote(let reason) = kind {
            return (snapshot, .refused(reason))
        }
        spent.insert(approval.nonce)
        var next = snapshot
        let applied = mutate(&next, offerID: plan.offerID, kind: kind)
        let summary: String
        if case .applied(let text, _) = applied {
            summary = text
        } else {
            summary = "Recorded"
        }
        next.history.insert(AuditRow(
            id: "audit-\(approval.nonce)",
            title: plan.title,
            detail: summary,
            state: .healthy,
            when: "Just now"
        ), at: 0)
        next.inFlightTitle = nil
        return (next, applied)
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

    private static func hostName(for offer: ControlOffer) -> String {
        switch offer.kind {
        case .serverChange, .sensitiveRead, .listenerChange:
            return "server"
        case .macChange, .readRequest:
            return "mac"
        case .notRemote:
            return "none"
        }
    }

    private static func mutate(
        _ snapshot: inout CompanionSnapshot, offerID: String, kind: ControlClass
    ) -> ApplyOutcome {
        if offerID.hasPrefix("refresh-") {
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
            let summary = paused ? "Wakes are paused in the fixture." : "Wakes are resumed in the fixture."
            return .applied(summary: summary + "\u{00A0} The Operator was not contacted.", ephemeral: nil)
        }
        if offerID.hasPrefix("resource/") {
            let field = offerID.split(separator: "/").dropFirst().first.map(String.init) ?? "field"
            snapshot.touch(id: "resource-\(field)", state: .healthy, detail: "Fixture value updated")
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
