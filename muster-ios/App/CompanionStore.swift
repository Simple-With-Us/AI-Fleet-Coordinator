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
    private let writeReceiptArchive: (Data, URL) throws -> Void
    private var persistedArchiveData: Data?
    private var archiveReadFailed = false
    private var authenticationSession: UUID?
    private var spent: Set<String> = []
    private var fixtureReporter: FixtureReporter?
    private var submittedFixtureJobs: Set<String>

    private struct ReceiptArchive: Codable {
        var receipts: [ActionReceipt]
        var fixtureReporter: FixtureReporter?
        var submittedFixtureJobs: Set<String>
    }

    private enum ReceiptArchiveError: Error {
        case invalid
        case changed
    }

    /// State of the sample remote, separate from the phone's last report and receipt list.
    private struct FixtureReporter: Codable {
        let jobID: String
        let completedAt: Date
        let state: ActionObservation.State
    }

    var isAuthenticating: Bool { authenticationSession != nil }
    var receiptStorageWarning: String? {
        archiveReadFailed ? Self.unreadableArchiveMessage(receiptArchiveURL) : nil
    }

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

    init(
        defaults: UserDefaults = .standard, receiptArchiveURL: URL? = CompanionStore.defaultReceiptArchiveURL,
        writeReceiptArchive: @escaping (Data, URL) throws -> Void = CompanionStore.writeAtomically
    ) {
        self.defaults = defaults
        self.receiptArchiveURL = receiptArchiveURL
        self.writeReceiptArchive = writeReceiptArchive
        let stored = defaults.string(forKey: Self.themeKey)
        theme = ThemeChoice(rawValue: stored ?? "") ?? .light
        let archive: ReceiptArchive?
        if let receiptArchiveURL {
            do {
                let data = try Self.readArchive(at: receiptArchiveURL)
                archive = try data.map { try Self.decodeArchive($0) }
                persistedArchiveData = data
            } catch {
                archive = nil
                archiveReadFailed = true
                resultText = Self.unreadableArchiveMessage(receiptArchiveURL)
            }
        } else {
            archive = nil
            archiveReadFailed = true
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
        guard checkArchive() else { return }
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

    func invalidateApprovalForBackground() {
        // Face ID can make a scene inactive. Only a full trip to the background ends review.
        authenticationSession = nil
        cancelPlan()
    }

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
        guard !archiveReadFailed, snapshot.connection == .fixture, receipt.source == .fixture else { return false }
        if receipt.offerID == Self.reporterRestartOffer, receipt.outcome == .unknown {
            return fixtureReporter?.jobID == receipt.id
        }
        return receipt.outcome == .submitted && submittedFixtureJobs.contains(receipt.id)
    }

    func checkStatus(for id: String) {
        guard let index = receipts.firstIndex(where: { $0.id == id }), canCheckStatus(receipts[index]) else { return }
        // The interrupted fixture job already ran. This reads its result by its original ID.
        let completionTime = fixtureReporter.flatMap { $0.jobID == id ? $0.completedAt : nil } ?? Date()
        var archive = currentArchive
        if archive.receipts[index].recordFixtureOutcome(.completed, at: completionTime) {
            archive.submittedFixtureJobs.remove(id)
            _ = commitArchive(archive)
        }
    }

    func canCheckUnit(_ receipt: ActionReceipt) -> Bool {
        !archiveReadFailed && snapshot.connection == .fixture && needsFollowUp(receipt)
    }

    func checkUnit(for id: String) {
        guard let reporter = fixtureReporter, let index = receipts.firstIndex(where: { $0.id == id }),
              canCheckUnit(receipts[index]) else { return }
        let receipt = receipts[index]
        let reading = ActionObservation(
            receiptID: id, host: receipt.binding.host, subjectID: receipt.subjectID,
            generation: "fixture-\(id)", observedAt: Date(), state: reporter.state
        )
        var archive = currentArchive
        guard archive.receipts[index].recordObservation(reading, source: .fixture), commitArchive(archive) else { return }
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
        guard checkArchive() else {
            cancelPlan()
            return
        }

        let kind = ControlPolicy.classify(reviewed.offerID)
        let startedAt = Date()
        let approval = Approval(
            offerID: reviewed.offerID,
            planHash: reviewed.planHash,
            host: reviewed.host,
            nonce: UUID().uuidString,
            deviceID: deviceID
        )
        let before = snapshot
        let receipt: ActionReceipt?
        if kind == .readRequest {
            receipt = nil
        } else {
            let pending = makePendingReceipt(reviewed, id: approval.nonce, startedAt: startedAt)
            var archive = currentArchive
            archive.receipts.insert(pending, at: 0)
            guard commitArchive(archive) else {
                if let failure = resultText { resultText = failure + "\u{00A0} The action did not run." }
                cancelPlan()
                return
            }
            receipt = pending
        }

        inFlight = true
        snapshot.inFlightTitle = reviewed.title
        defer {
            snapshot.inFlightTitle = nil
            inFlight = false
            cancelPlan()
        }

        let (next, outcome) = CompanionEngine.apply(
            approval: approval, plan: reviewed, snapshot: snapshot, spent: &spent
        )
        if let receipt {
            finishRecordedAction(receipt, kind: kind, outcome: outcome, before: before, next: next)
        } else {
            switch outcome {
            case .applied(let summary, _):
                snapshot = next
                snapshot.reconcileCards()
                resultText = summary
            case .refused(let reason): resultText = reason
            case .notKnown: resultText = "The refresh result is unknown."
            }
        }
    }

    private func makePendingReceipt(_ plan: ActionPlan, id: String, startedAt: Date) -> ActionReceipt {
        let binding = ActionReceiptBinding(id: id, offerID: plan.offerID, host: plan.host, planHash: plan.planHash)
        let subject = plan.offerID.split(separator: "/").dropFirst().first.map(String.init) ?? plan.offerID
        var receipt = ActionReceipt(
            binding: binding, title: plan.title, subjectID: subject, source: .fixture, createdAt: startedAt
        )
        // A quit during execution must reopen this action as unresolved. Only a
        // separately committed outcome may replace the original receipt.
        receipt.markOutcomeUnknown()
        return receipt
    }

    private func finishRecordedAction(
        _ pending: ActionReceipt, kind: ControlClass, outcome: ApplyOutcome,
        before: CompanionSnapshot, next: CompanionSnapshot
    ) {
        var archive = currentArchive
        var receipt = pending
        var next = next
        var waitsForReporter = false
        let reportedAt = max(Date(), pending.createdAt)

        switch outcome {
        case .applied:
            if pending.offerID == Self.reporterRestartOffer,
               let unit = next.units.first(where: { $0.id == Self.reporterID }) {
                let state: ActionObservation.State
                switch unit.state {
                case .healthy: state = .running
                case .unavailable: state = .stopped
                case .attention: state = .needsAttention
                }
                archive.fixtureReporter = FixtureReporter(jobID: pending.id, completedAt: reportedAt, state: state)
                // Keep the old report until a separately saved observation proves that a new report appeared.
                next.units = before.units
                next.history = before.history
                waitsForReporter = true
            } else if pending.offerID.hasPrefix("update/") || pending.offerID.hasPrefix("redeploy/") {
                archive.submittedFixtureJobs.insert(pending.id)
                receipt.recordFixtureOutcome(.submitted, at: reportedAt)
                next.history = before.history
            } else {
                receipt.recordFixtureOutcome(.completed, at: reportedAt)
            }
        case .refused:
            receipt.recordFixtureOutcome(.refused, at: reportedAt)
        case .notKnown:
            openedReceiptID = pending.id
            return
        }

        guard let index = archive.receipts.firstIndex(where: { $0.id == pending.id }) else { return }
        archive.receipts[index] = receipt
        guard commitArchive(archive) else {
            if let failure = resultText { resultText = failure + "\u{00A0} The action outcome remains unknown." }
            openedReceiptID = pending.id
            return
        }

        if case .applied = outcome {
            snapshot = next
            if waitsForReporter { markReporterWaiting() }
            snapshot.reconcileCards()
        }

        if case .applied(let summary, let content) = outcome, kind == .sensitiveRead {
            resultText = summary
            ephemeral = content
        } else {
            if case .refused(let reason) = outcome { resultText = reason }
            openedReceiptID = receipt.id
        }
    }

    private var currentArchive: ReceiptArchive {
        ReceiptArchive(receipts: receipts, fixtureReporter: fixtureReporter, submittedFixtureJobs: submittedFixtureJobs)
    }

    private func checkArchive() -> Bool {
        guard let receiptArchiveURL, !archiveReadFailed else {
            resultText = Self.unreadableArchiveMessage(receiptArchiveURL)
            return false
        }
        do {
            guard try Self.readArchive(at: receiptArchiveURL) == persistedArchiveData else {
                throw ReceiptArchiveError.changed
            }
            return true
        } catch {
            archiveReadFailed = true
            resultText = Self.unreadableArchiveMessage(receiptArchiveURL)
            return false
        }
    }

    private func commitArchive(_ archive: ReceiptArchive) -> Bool {
        guard checkArchive(), let receiptArchiveURL else { return false }
        do {
            let data = try JSONEncoder().encode(archive)
            try writeReceiptArchive(data, receiptArchiveURL)
            persistedArchiveData = data
            receipts = archive.receipts
            fixtureReporter = archive.fixtureReporter
            submittedFixtureJobs = archive.submittedFixtureJobs
            return true
        } catch {
            resultText = "Muster could not save \(receiptArchiveURL.lastPathComponent)."
            return false
        }
    }

    private static func readArchive(at url: URL) throws -> Data? {
        do {
            return try Data(contentsOf: url)
        } catch where archiveIsMissing(error) {
            return nil
        }
    }

    private static func decodeArchive(_ data: Data) throws -> ReceiptArchive {
        let archive = try JSONDecoder().decode(ReceiptArchive.self, from: data)
        let ids = Set(archive.receipts.map(\.id))
        guard !ids.contains(""), ids.count == archive.receipts.count else { throw ReceiptArchiveError.invalid }
        if let reporter = archive.fixtureReporter {
            guard archive.receipts.contains(where: {
                $0.id == reporter.jobID && $0.source == .fixture && $0.offerID == reporterRestartOffer
                    && ($0.outcome == .unknown || $0.outcome == .completed)
            }) else { throw ReceiptArchiveError.invalid }
        }
        let submittedIDs = Set(archive.receipts.filter {
            $0.source == .fixture && $0.outcome == .submitted
        }.map(\.id))
        guard archive.submittedFixtureJobs.isSubset(of: submittedIDs) else { throw ReceiptArchiveError.invalid }
        return archive
    }

    private static func unreadableArchiveMessage(_ url: URL?) -> String {
        guard let url else { return "The action receipt file is unavailable.  Action controls are locked." }
        return "Muster could not read \(url.lastPathComponent).  Action controls are locked."
    }

    nonisolated private static func writeAtomically(_ data: Data, to url: URL) throws {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        #if os(iOS)
        try data.write(to: url, options: [.atomic, .completeFileProtection])
        #else
        try data.write(to: url, options: .atomic)
        #endif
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
