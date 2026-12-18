import Foundation
import MusterKit
import Observation

@MainActor
@Observable
final class CompanionStore {
    var snapshot: CompanionSnapshot
    var theme: ThemeChoice
    private(set) var plan: ActionPlan?
    private(set) var secondTapArmed = false
    private(set) var resultText: String?
    private(set) var ephemeral: String?
    private(set) var inFlight = false
    private(set) var receipts: [ActionReceipt]
    var openedReceiptID: String?
    var pairingDraft = ""

    private var reports = PublishedReadings()
    private var reportSession: UUID?
    private let defaults: UserDefaults
    private let receiptArchiveURL: URL?
    private var archiveReadFailed = false
    private var authenticationSession: UUID?
    private var spent: Set<String> = []
    private var fixtureReporter: FixtureReporter?
    private var submittedFixtureJobs: Set<String>

    private struct ReceiptArchive: Codable {
        let receipts: [ActionReceipt]
        let fixtureReporter: FixtureReporter?
        let submittedFixtureJobs: Set<String>
    }

    /// State of the sample remote, separate from the phone's last report and receipt list.
    private struct FixtureReporter: Codable {
        let jobID: String
        let completedAt: Date
        let state: ActionObservation.State
    }

    var isAuthenticating: Bool { authenticationSession != nil }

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

    init(defaults: UserDefaults = .standard, receiptArchiveURL: URL? = CompanionStore.defaultReceiptArchiveURL) {
        self.defaults = defaults
        self.receiptArchiveURL = receiptArchiveURL
        let stored = defaults.string(forKey: Self.themeKey)
        theme = ThemeChoice(rawValue: stored ?? "") ?? .light
        let archive: ReceiptArchive?
        if let receiptArchiveURL {
            do {
                let data = try Data(contentsOf: receiptArchiveURL)
                archive = try JSONDecoder().decode(ReceiptArchive.self, from: data)
            } catch where Self.archiveIsMissing(error) {
                archive = nil
            } catch {
                archive = nil
                archiveReadFailed = true
                resultText = "Saved action receipts could not be opened."
            }
        } else {
            archive = nil
        }
        #if DEBUG
        receipts = archive?.receipts ?? []
        fixtureReporter = archive?.fixtureReporter
        submittedFixtureJobs = archive?.submittedFixtureJobs ?? []
        snapshot = .fixture
        restoreReporterReading()
        #else
        receipts = archive?.receipts.filter { $0.source == .host } ?? []
        fixtureReporter = nil
        submittedFixtureJobs = []
        snapshot = .disconnected
        #endif
    }

    func setTheme(_ choice: ThemeChoice) {
        theme = choice
        defaults.set(choice.rawValue, forKey: Self.themeKey)
    }

    func begin(_ offer: ControlOffer, cpuWeight: Int? = nil) {
        guard plan == nil, !inFlight, !isAuthenticating else { return }
        if let unresolved = receipts.first(where: { $0.offerID == offer.id && $0.isPending }) {
            openedReceiptID = unresolved.id
            return
        }
        switch CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: inFlight, cpuWeight: cpuWeight) {
        case .success(let proposed):
            plan = proposed
            secondTapArmed = false
            dismissResult()
            if offer.kind == .readRequest {
                execute(proposed)
            }
        case .failure(let reason):
            dismissResult()
            resultText = reason.message
        }
    }

    func armSecondTap() {
        guard !isAuthenticating, !inFlight, plan?.needsSecondTap == true else { return }
        secondTapArmed = true
    }

    func beginAuthentication(for reviewed: ActionPlan) -> UUID? {
        guard plan == reviewed, !isAuthenticating, !inFlight,
              !reviewed.needsSecondTap || secondTapArmed else { return nil }
        let session = UUID()
        authenticationSession = session
        return session
    }

    func finishAuthentication(for reviewed: ActionPlan, session: UUID, approved: Bool) {
        guard authenticationSession == session, plan == reviewed else { return }
        authenticationSession = nil
        if approved {
            execute(reviewed)
        }
    }

    #if DEBUG
    /// The simulator can exercise the fixture flow without claiming biometric approval.
    func approve() {
        guard let plan, snapshot.connection == .fixture, !isAuthenticating, !inFlight else { return }
        if plan.needsSecondTap && !secondTapArmed {
            armSecondTap()
            return
        }
        execute(plan)
    }
    #endif

    func cancelPlan() {
        guard !isAuthenticating, !inFlight else { return }
        plan = nil
        secondTapArmed = false
    }

    func dismissResult() {
        resultText = nil
        ephemeral = nil
    }

    func dismissSensitiveResult() {
        if ephemeral != nil { dismissResult() }
    }

    func needsFollowUp(_ receipt: ActionReceipt) -> Bool {
        receipt.source == .fixture && receipt.offerID == Self.reporterRestartOffer
            && receipt.outcome == .completed && receipt.observation == nil
            && fixtureReporter?.jobID == receipt.id
    }

    func canCheckStatus(_ receipt: ActionReceipt) -> Bool {
        guard snapshot.connection == .fixture, receipt.source == .fixture else { return false }
        if receipt.offerID == Self.reporterRestartOffer, receipt.outcome == .unknown {
            return fixtureReporter?.jobID == receipt.id
        }
        return receipt.outcome == .submitted && submittedFixtureJobs.contains(receipt.id)
    }

    func checkStatus(for id: String) {
        guard let index = receipts.firstIndex(where: { $0.id == id }), canCheckStatus(receipts[index]) else { return }
        // The interrupted fixture job already ran. This reads its result by its original ID.
        let completionTime = fixtureReporter.flatMap { $0.jobID == id ? $0.completedAt : nil } ?? Date()
        if receipts[index].recordFixtureOutcome(.completed, at: completionTime) {
            submittedFixtureJobs.remove(id)
            saveReceipts()
        }
    }

    func canCheckUnit(_ receipt: ActionReceipt) -> Bool {
        snapshot.connection == .fixture && needsFollowUp(receipt)
    }

    func checkUnit(for id: String) {
        guard let reporter = fixtureReporter, let index = receipts.firstIndex(where: { $0.id == id }),
              canCheckUnit(receipts[index]) else { return }
        let receipt = receipts[index]
        let reading = ActionObservation(
            receiptID: id, host: receipt.binding.host, subjectID: receipt.subjectID,
            generation: "fixture-\(id)", observedAt: Date(), state: reporter.state
        )
        guard receipts[index].recordObservation(reading, source: .fixture) else { return }
        saveReceipts()
        applyReporterObservation(reading)
    }

    #if DEBUG
    func pairFixture() -> String? {
        let code = pairingDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard CompanionSnapshot.acceptPairingCode(code) else {
            return "That code does not match the fixture host.\u{00A0} Nothing was paired."
        }
        guard !isAuthenticating, !inFlight else { return "Finish the open action first." }
        resetReports()
        snapshot = .fixture
        pairingDraft = ""
        restoreReporterReading()
        return nil
    }
    #endif

    // Only the paired transport may establish a session or supply authenticated,
    // decrypted projections. A late callback from an old pairing cannot repopulate the UI.
    func startReportSession() -> UUID? {
        guard snapshot.connection == .disconnected, reportSession == nil,
              !inFlight, !isAuthenticating else { return nil }
        let session = UUID()
        reportSession = session
        return session
    }

    func receiveVerifiedReport(
        session: UUID, metadata: PublishedReadingMetadata, payload: Data, now: Date
    ) throws {
        guard reportSession == session, snapshot.connection != .fixture else {
            throw PublishedReadingError.unsupported
        }
        try reports.ingest(metadata, payload: payload, now: now)
        refreshReportAges(at: now)
    }

    func refreshReportAges(at now: Date) {
        guard reportSession != nil else { return }
        snapshot = reports.snapshot(at: now)
    }

    private func resetReports() {
        reportSession = nil
        reports = PublishedReadings()
    }

    func disconnect() {
        guard !isAuthenticating, !inFlight else { return }
        resetReports()
        pairingDraft = ""
        snapshot = .disconnected
        cancelPlan()
        dismissResult()
        openedReceiptID = nil
        spent.removeAll()
    }

    private func execute(_ reviewed: ActionPlan) {
        guard plan == reviewed, !inFlight, !isAuthenticating,
              !reviewed.needsSecondTap || secondTapArmed else { return }
        inFlight = true
        snapshot.inFlightTitle = reviewed.title
        let startedAt = Date()
        let approval = Approval(
            offerID: reviewed.offerID,
            planHash: reviewed.planHash,
            host: reviewed.host,
            nonce: UUID().uuidString,
            deviceID: deviceID
        )
        let before = snapshot
        let (next, outcome) = CompanionEngine.apply(
            approval: approval, plan: reviewed, snapshot: snapshot, spent: &spent
        )

        snapshot = next
        let submitted = reviewed.offerID.hasPrefix("update/") || reviewed.offerID.hasPrefix("redeploy/")
        let interrupted: Bool
        if reviewed.offerID == Self.reporterRestartOffer, case .applied = outcome,
           let unit = next.units.first(where: { $0.id == Self.reporterID }) {
            interrupted = true
            let state: ActionObservation.State
            switch unit.state {
            case .healthy: state = .running
            case .unavailable: state = .stopped
            case .attention: state = .needsAttention
            }
            fixtureReporter = FixtureReporter(jobID: approval.nonce, completedAt: Date(), state: state)
            // The engine changed the sample host's state. The old report stays visible
            // until the phone separately asks for and observes a new report generation.
            snapshot.units = before.units
            markReporterWaiting()
        } else {
            interrupted = false
        }
        if interrupted || submitted {
            // These need their receipt before the phone can show a terminal result.
            snapshot.history = before.history
        }
        snapshot.inFlightTitle = nil
        snapshot.reconcileCards()
        inFlight = false
        plan = nil
        secondTapArmed = false

        switch outcome {
        case .applied(let summary, let content):
            switch ControlPolicy.classify(reviewed.offerID) {
            case .readRequest:
                resultText = summary
            case .sensitiveRead:
                appendReceipt(reviewed, id: approval.nonce, startedAt: startedAt, outcome: .completed, open: false)
                resultText = summary
                ephemeral = content
            default:
                let receiptOutcome: ActionReceipt.Outcome
                if interrupted {
                    receiptOutcome = .unknown
                } else if submitted {
                    submittedFixtureJobs.insert(approval.nonce)
                    receiptOutcome = .submitted
                } else {
                    receiptOutcome = .completed
                }
                appendReceipt(
                    reviewed, id: approval.nonce, startedAt: startedAt,
                    outcome: receiptOutcome, open: true
                )
            }
        case .refused(let reason):
            resultText = reason
        case .notKnown:
            appendReceipt(reviewed, id: approval.nonce, startedAt: startedAt, outcome: .unknown, open: true)
        }
    }

    private func appendReceipt(
        _ plan: ActionPlan, id: String, startedAt: Date, outcome: ActionReceipt.Outcome, open: Bool
    ) {
        let binding = ActionReceiptBinding(id: id, offerID: plan.offerID, host: plan.host, planHash: plan.planHash)
        let subject = plan.offerID.split(separator: "/").dropFirst().first.map(String.init) ?? plan.offerID
        var receipt = ActionReceipt(
            binding: binding, title: plan.title, subjectID: subject, source: .fixture, createdAt: startedAt
        )
        if outcome == .unknown {
            receipt.markOutcomeUnknown()
        } else {
            receipt.recordFixtureOutcome(outcome, at: Date())
        }
        receipts.insert(receipt, at: 0)
        saveReceipts()
        if open { openedReceiptID = receipt.id }
    }

    private func saveReceipts() {
        let archive = ReceiptArchive(
            receipts: receipts, fixtureReporter: fixtureReporter, submittedFixtureJobs: submittedFixtureJobs
        )
        guard let receiptArchiveURL, !archiveReadFailed else {
            resultText = "Action receipts could not be saved.  They are available for this session."
            return
        }
        do {
            try FileManager.default.createDirectory(at: receiptArchiveURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            let data = try JSONEncoder().encode(archive)
            #if os(iOS)
            try data.write(to: receiptArchiveURL, options: [.atomic, .completeFileProtection])
            #else
            try data.write(to: receiptArchiveURL, options: .atomic)
            #endif
        } catch {
            resultText = "Action receipts could not be saved.  They are available for this session."
        }
    }

    private func restoreReporterReading() {
        let reporterReceipts = receipts.filter { $0.source == .fixture && $0.offerID == Self.reporterRestartOffer }
        if let observation = reporterReceipts.lazy.compactMap(\.observation).first {
            applyReporterObservation(observation)
        }
        if let receipt = reporterReceipts.first, receipt.observation == nil,
           receipt.outcome == .unknown || receipt.outcome == .completed {
            markReporterWaiting()
        }
    }

    private func markReporterWaiting() {
        guard let index = snapshot.units.firstIndex(where: { $0.id == Self.reporterID }) else { return }
        snapshot.units[index].recovery = .waitingForReport
    }

    private func applyReporterObservation(_ reading: ActionObservation) {
        guard let index = snapshot.units.firstIndex(where: { $0.id == reading.subjectID }) else { return }
        switch reading.state {
        case .running: snapshot.units[index].state = .healthy
        case .stopped: snapshot.units[index].state = .unavailable
        case .needsAttention: snapshot.units[index].state = .attention
        }
        snapshot.units[index].detail = reading.state.title + " in the fixture"
        snapshot.units[index].observation = ObservationStamp(
            collectedAt: reading.observedAt, validFor: 45 * 60, generation: reading.generation
        )
        snapshot.units[index].recovery = nil
        snapshot.reconcileCards()
    }

    private var deviceID: String {
        if let existing = defaults.string(forKey: Self.deviceKey), !existing.isEmpty {
            return existing
        }
        let made = UUID().uuidString
        defaults.set(made, forKey: Self.deviceKey)
        return made
    }

    private static let reporterID = "unit-status"
    private static let reporterRestartOffer = "unit/unit-status/restart"
    private static let deviceKey = "MusterIOS.deviceID"
    private static let themeKey = "MusterIOS.theme"
    private static func archiveIsMissing(_ error: Error) -> Bool {
        let error = error as NSError
        if error.domain == NSPOSIXErrorDomain {
            return error.code == Int(POSIXErrorCode.ENOENT.rawValue)
        }
        return error.domain == NSCocoaErrorDomain
            && [CocoaError.fileReadNoSuchFile.rawValue, CocoaError.fileNoSuchFile.rawValue].contains(error.code)
    }

    nonisolated private static var defaultReceiptArchiveURL: URL? {
        #if DEBUG
        let filename = "sample-receipts-v1.json"
        #else
        let filename = "action-receipts-v1.json"
        #endif
        return FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
            .appendingPathComponent("MusterIOS", isDirectory: true)
            .appendingPathComponent(filename)
    }
}
