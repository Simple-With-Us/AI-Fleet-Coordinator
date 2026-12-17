import Foundation
import MusterKit
import Observation

@MainActor
@Observable
final class CompanionStore {
    var snapshot: CompanionSnapshot
    var theme: ThemeChoice
    var plan: ActionPlan?
    var secondTapArmed = false
    var resultText: String?
    var ephemeral: String?
    var inFlight = false
    var pairingDraft = ""
    private var spent: Set<String> = []

    enum ThemeChoice: String, CaseIterable, Identifiable {
        case light
        case system
        case dark

        var id: String { rawValue }

        var title: String {
            switch self {
            case .light: return "Light"
            case .system: return "System"
            case .dark: return "Dark"
            }
        }
    }

    init() {
        let stored = UserDefaults.standard.string(forKey: Self.themeKey)
        theme = ThemeChoice(rawValue: stored ?? "") ?? .light
        #if DEBUG
        snapshot = .fixture
        #else
        snapshot = .disconnected
        #endif
    }

    func setTheme(_ choice: ThemeChoice) {
        theme = choice
        UserDefaults.standard.set(choice.rawValue, forKey: Self.themeKey)
    }

    func begin(_ offer: ControlOffer) {
        switch CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: inFlight) {
        case .success(let plan):
            self.plan = plan
            secondTapArmed = false
            resultText = nil
            ephemeral = nil
        case .failure(let reason):
            resultText = reason.message
            ephemeral = nil
            plan = nil
        }
    }

    func armSecondTap() {
        guard plan?.needsSecondTap == true else { return }
        secondTapArmed = true
    }

    func approve() {
        guard let plan else { return }
        if plan.needsSecondTap && !secondTapArmed {
            armSecondTap()
            return
        }
        inFlight = true
        snapshot.inFlightTitle = plan.title
        let approval = Approval(
            offerID: plan.offerID,
            planHash: plan.planHash,
            host: plan.host,
            nonce: UUID().uuidString,
            deviceID: deviceID
        )
        let (next, outcome) = CompanionEngine.apply(
            approval: approval, plan: plan, snapshot: snapshot, spent: &spent
        )
        snapshot = next
        snapshot.reconcileCards()
        inFlight = false
        self.plan = nil
        secondTapArmed = false
        switch outcome {
        case .applied(let summary, let ephemeral):
            resultText = summary
            self.ephemeral = ephemeral
        case .refused(let reason):
            resultText = reason
            ephemeral = nil
        case .notKnown:
            resultText = "Not known whether it ran."
            ephemeral = nil
        }
    }

    func cancelPlan() {
        plan = nil
        secondTapArmed = false
    }

    func dismissResult() {
        resultText = nil
        ephemeral = nil
    }

    #if DEBUG
    func pairFixture() -> String? {
        let code = pairingDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard CompanionSnapshot.acceptPairingCode(code) else {
            return "That code does not match the fixture host.\u{00A0} Nothing was paired."
        }
        snapshot = .fixture
        return nil
    }
    #endif

    func disconnect() {
        snapshot = .disconnected
        plan = nil
        inFlight = false
        spent.removeAll()
    }

    private var deviceID: String {
        let key = "MusterIOS.deviceID"
        if let existing = UserDefaults.standard.string(forKey: key), !existing.isEmpty {
            return existing
        }
        let made = UUID().uuidString
        UserDefaults.standard.set(made, forKey: key)
        return made
    }

    private static let themeKey = "MusterIOS.theme"
}
