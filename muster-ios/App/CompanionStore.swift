import Dispatch
import Foundation
import MusterKit
import Observation

/// The receipt archive is read, encoded and written here, never on the main actor.  The
/// queue is serial, so two writes still land in the order the actions produced them.
private let receiptArchiveQueue = DispatchQueue(label: "services.muster.ios.receipt-archive", qos: .userInitiated)

@MainActor
@Observable
final class CompanionStore {
    private var storedSnapshot: CompanionSnapshot
    /// Bumped on every snapshot change, so a cached panel presentation is rebuilt once.
    private var snapshotGeneration = 0
    private var presentationCache: [PhoneDestination: CachedPresentation] = [:]
    var snapshot: CompanionSnapshot {
        get { storedSnapshot }
        set {
            storedSnapshot = newValue
            snapshotGeneration &+= 1
        }
    }
    /// Changes whenever the snapshot does, so a screen can tell that a derivation it
    /// already built is still current.
    var snapshotRevision: Int { snapshotGeneration }
    var theme: ThemeChoice
    private(set) var plan: ActionPlan?
    private(set) var secondTapArmed = false
    private(set) var resultText: String?
    private(set) var ephemeral: String?
    private(set) var inFlight = false
    private(set) var receipts: [ActionReceipt] = []
    var openedReceiptID: String?
    var pairingDraft = ""
    /// True while the phone shows the labeled sample host on purpose.  Only
    /// `startSamplePreview()` sets it and only `stopSamplePreview()` or `disconnect()`
    /// clears it, so the Settings toggle always matches what the screens show.
    private(set) var samplePreviewActive = false

    private var reports = PublishedReadings()
    private var reportSession: UUID?
    private var reportGeneration = UUID()
    let defaults: UserDefaults
    private let receiptArchiveURL: URL?
    private let snapshotCache: SnapshotCaching
    private var budgets = RefreshBudget()
    private let readReceiptArchive: @Sendable (URL) throws -> Data?
    private let writeReceiptArchive: @Sendable (Data, URL) throws -> Void
    private var persistedArchiveData: Data?
    private var archiveAccess: ReceiptArchiveAccess = .ready
    /// Changes whenever the receipt archive is hydrated or committed, so a screen can
    /// tell that a derivation built from the receipts is still current.
    @ObservationIgnored private(set) var archiveRevision = 0
    /// True while one action is reading or writing the receipt archive.  The archive work
    /// leaves the main actor, so a second action waits for the first to finish instead of
    /// starting in the gap and interleaving; this keeps actions in the order the owner
    /// tapped them, and no action is silently dropped for arriving during the wait.
    private var archiveBusy = false
    private var authenticationSession: UUID?
    private var spent: Set<String> = []
    private var fixtureReporter: FixtureReporter?
    private var submittedFixtureResults: [String: FixtureSubmissionResult] = [:]
    /// The search text of the current snapshot, kept for as long as the snapshot is.
    @ObservationIgnored private var cachedSearchIndex: (generation: Int, index: SnapshotSearchIndex)?

    /// The phone is drawing from the saved copy of a verified report, so every panel
    /// stays out of date until a fresh report replaces it.
    private(set) var restoredFromCache = false
    private(set) var isRefreshing = false
    /// True while one refresh attempt runs, so a control can show progress.  The panel
    /// loading state still follows `isRefreshing`, which only a paired transport sets.
    private(set) var refreshInFlight = false
    private(set) var lastFetchFailed = false
    /// What the last refresh attempt said, shown until the next one.
    private(set) var refreshNotice: String?
    /// Enrollment installs a mailbox read here.  Before enrollment a refresh only
    /// re-reads what the phone already holds.
    ///
    /// The handler is retained by the store, so a transport that holds the store must
    /// capture it weakly (`[weak store]`) or the pair keeps each other alive.
    var refreshHandler: ((RefreshKind) async -> Void)?

    private struct CachedPresentation {
        let generation: Int
        let bucket: Int
        let flags: Int
        let value: PanelPresentation
    }

    private struct ReceiptArchive: Codable, Sendable {
        var receipts: [ActionReceipt]
        var fixtureReporter: FixtureReporter?
        var submittedFixtureResults: [String: FixtureSubmissionResult]?
        // The old schema recorded IDs without a host result. Decode it for validation only.
        var submittedFixtureJobs: Set<String>? = nil

        var results: [String: FixtureSubmissionResult] {
            get { submittedFixtureResults ?? [:] }
            set { submittedFixtureResults = newValue }
        }
    }

    private enum ReceiptArchiveError: Error {
        case invalid
        case changed
    }

    private enum ReceiptArchiveAccess {
        case ready
        case awaitingInitialUnlock
        case blocked
    }

    /// State of the sample remote, separate from the phone's last report and receipt list.
    private struct FixtureReporter: Codable, Sendable {
        let jobID: String
        let completedAt: Date
        let state: ActionObservation.State
    }

    private struct FixtureSubmissionResult: Codable, Sendable {
        let binding: ActionReceiptBinding
        let completedAt: Date
    }

    var isAuthenticating: Bool { authenticationSession != nil }
    private var archiveReadFailed: Bool { archiveAccess != .ready }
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
        snapshotCache: SnapshotCaching = FileSnapshotCache(url: FileSnapshotCache.defaultURL),
        readReceiptArchive: @escaping @Sendable (URL) throws -> Data? = { try CompanionStore.readArchive(at: $0) },
        writeReceiptArchive: @escaping @Sendable (Data, URL) throws -> Void = {
            try CompanionStore.writeAtomically($0, to: $1)
        }
    ) {
        self.defaults = defaults
        self.receiptArchiveURL = receiptArchiveURL
        self.snapshotCache = snapshotCache
        self.readReceiptArchive = readReceiptArchive
        self.writeReceiptArchive = writeReceiptArchive
        let stored = defaults.string(forKey: Self.themeKey)
        theme = ThemeChoice(rawValue: stored ?? "") ?? .light
        #if DEBUG
        storedSnapshot = .fixture
        #else
        storedSnapshot = .disconnected
        #endif
        // The launch read stays synchronous: it is one small file read once, and the
        // first frame must already know whether action controls are locked.  Every read
        // and write after launch leaves the main actor.
        if let receiptArchiveURL {
            do {
                try hydrateArchive(readReceiptArchive(receiptArchiveURL))
            } catch {
                archiveAccess = Self.archiveReadIsDenied(error) ? .awaitingInitialUnlock : .blocked
                resultText = Self.unreadableArchiveMessage(receiptArchiveURL)
            }
        } else {
            archiveAccess = .blocked
        }
    }

    private func hydrateArchive(_ data: Data?) throws {
        let archive = try data.map { try Self.decodeArchive($0) }
        persistedArchiveData = data
        #if DEBUG
        receipts = archive?.receipts ?? []
        fixtureReporter = archive?.fixtureReporter
        submittedFixtureResults = archive?.results ?? [:]
        if snapshot.connection == .fixture { restoreReporterReading() }
        #else
        receipts = archive?.receipts.filter { $0.source == .host } ?? []
        #endif
        archiveAccess = .ready
        archiveRevision &+= 1
    }

    func recoverInitialReceiptArchive() async {
        guard archiveAccess == .awaitingInitialUnlock, let receiptArchiveURL else { return }
        do {
            // A denied read gives no evidence that the file can be safely treated as absent.
            guard let data = try await readArchiveData(receiptArchiveURL) else {
                archiveAccess = .blocked
                return
            }
            try hydrateArchive(data)
            if resultText == Self.unreadableArchiveMessage(receiptArchiveURL) { dismissResult() }
        } catch where Self.archiveReadIsDenied(error) {
            return
        } catch {
            archiveAccess = .blocked
        }
    }

    /// Reads the archive off the main actor and hands the bytes back.
    private func readArchiveData(_ url: URL) async throws -> Data? {
        let read = readReceiptArchive
        return try await withCheckedThrowingContinuation { continuation in
            receiptArchiveQueue.async {
                continuation.resume(with: Result { try read(url) })
            }
        }
    }

    /// Encodes and writes the archive off the main actor, and hands the written bytes
    /// back so the next check compares against exactly what the file now holds.
    private func writeArchiveData(_ archive: ReceiptArchive, to url: URL) async throws -> Data {
        let write = writeReceiptArchive
        return try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Data, Error>) in
            receiptArchiveQueue.async {
                continuation.resume(with: Result {
                    let data = try JSONEncoder().encode(archive)
                    try write(data, url)
                    return data
                })
            }
        }
    }

    func setTheme(_ choice: ThemeChoice) {
        theme = choice
        defaults.set(choice.rawValue, forKey: Self.themeKey)
    }

    /// Waits until the action holding the receipt archive finishes.  The holder clears
    /// the flag in a `defer` and its archive work suspends off the main actor, so the
    /// holder runs to completion while a later action waits here.
    /// Returns false when the wait is cancelled: the caller must stop rather than
    /// proceed, because the archive is still held by the action that was busy.
    private func waitForArchive() async -> Bool {
        while archiveBusy {
            do {
                try await Task.sleep(nanoseconds: 10_000_000)
            } catch {
                return false
            }
        }
        return true
    }

    func begin(_ offer: ControlOffer, cpuWeight: Int? = nil) async {
        guard await waitForArchive() else { return }
        guard plan == nil, !inFlight, !isAuthenticating else { return }
        archiveBusy = true
        defer { archiveBusy = false }
        guard await checkArchive() else { return }
        if let unresolved = receipts.first(where: { $0.offerID == offer.id && ($0.isPending || needsFollowUp($0)) }) {
            openedReceiptID = unresolved.id
            return
        }
        switch CompanionEngine.plan(offer: offer, snapshot: snapshot, inFlight: inFlight, cpuWeight: cpuWeight) {
        case .success(let proposed):
            plan = proposed
            secondTapArmed = false
            dismissResult()
            if offer.kind == .readRequest {
                await execute(proposed)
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

    func finishAuthentication(for reviewed: ActionPlan, session: UUID, approved: Bool) async {
        guard authenticationSession == session, plan == reviewed else { return }
        authenticationSession = nil
        guard approved else { return }
        // The biometric approval is already spent at this point, so the approved action
        // waits for the archive instead of being discarded when one is in progress.
        guard await waitForArchive() else { return }
        archiveBusy = true
        defer { archiveBusy = false }
        await execute(reviewed)
    }

    #if DEBUG
    /// The simulator can exercise the fixture flow without claiming biometric approval.
    func approve() async {
        guard await waitForArchive() else { return }
        guard let plan, snapshot.connection == .fixture, !isAuthenticating, !inFlight else { return }
        if plan.needsSecondTap && !secondTapArmed {
            armSecondTap()
            return
        }
        archiveBusy = true
        defer { archiveBusy = false }
        await execute(plan)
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
        Self.awaitsReporterObservation(receipt) && fixtureReporter?.jobID == receipt.id
    }

    func canCheckStatus(_ receipt: ActionReceipt) -> Bool {
        fixtureCompletionTime(for: receipt) != nil
    }

    func checkStatus(for id: String) async {
        guard await waitForArchive() else { return }
        guard let index = receipts.firstIndex(where: { $0.id == id }),
              let completionTime = fixtureCompletionTime(for: receipts[index]) else { return }
        archiveBusy = true
        defer { archiveBusy = false }
        var archive = currentArchive
        var receipt = archive.receipts[index]
        guard receipt.recordFixtureOutcome(.completed, at: completionTime) else { return }
        // A newly settled receipt belongs in the retention window even when the host
        // completed it long ago. Its source timestamp remains the original one.
        archive.receipts.remove(at: index)
        archive.receipts.insert(receipt, at: 0)
        archive.results.removeValue(forKey: id)
        _ = await commitArchive(archive)
    }

    private func fixtureCompletionTime(for receipt: ActionReceipt) -> Date? {
        guard !archiveReadFailed, snapshot.connection == .fixture, receipt.source == .fixture else { return nil }
        if receipt.offerID == Self.reporterRestartOffer, receipt.outcome == .unknown,
           let reporter = fixtureReporter, reporter.jobID == receipt.id {
            return reporter.completedAt
        }
        guard receipt.outcome == .submitted, let result = submittedFixtureResults[receipt.id],
              Self.matchesSubmission(result, receipt: receipt) else { return nil }
        return result.completedAt
    }

    func canCheckUnit(_ receipt: ActionReceipt) -> Bool {
        !archiveReadFailed && snapshot.connection == .fixture && needsFollowUp(receipt)
    }

    func checkUnit(for id: String) async {
        guard await waitForArchive() else { return }
        guard let reporter = fixtureReporter, let index = receipts.firstIndex(where: { $0.id == id }),
              canCheckUnit(receipts[index]) else { return }
        archiveBusy = true
        defer { archiveBusy = false }
        let receipt = receipts[index]
        let reading = ActionObservation(
            receiptID: id, host: receipt.binding.host, subjectID: Self.reporterID,
            generation: "fixture-\(id)", observedAt: Date(), state: reporter.state
        )
        var archive = currentArchive
        guard archive.receipts[index].recordObservation(reading, source: .fixture),
              await commitArchive(archive) else { return }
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
        restoredFromCache = false
        lastFetchFailed = false
        pairingDraft = ""
        restoreReporterReading()
        return nil
    }
    #endif

    /// Switches to the labeled sample host so every panel can be explored before a Mac is
    /// paired.  Nothing is paired, nothing is written to preferences and no bridge is
    /// contacted, so every launch still starts disconnected.  An open report session keeps
    /// its own view: the preview does not start while one is live.
    func startSamplePreview() {
        guard !isAuthenticating, !inFlight, reportSession == nil else { return }
        resetReports()
        snapshot = Self.samplePreviewSnapshot
        samplePreviewActive = true
        restoredFromCache = false
        lastFetchFailed = false
        refreshNotice = nil
        pairingDraft = ""
        restoreReporterReading()
    }

    /// Returns to the disconnected first run.  Receipts stay readable exactly as they do
    /// after `disconnect()`, and a later launch still loads only host receipts from the
    /// archive, so nothing a preview wrote can come back as a host receipt.
    func stopSamplePreview() {
        guard samplePreviewActive, !isAuthenticating, !inFlight else { return }
        resetReports()
        snapshot = .disconnected
        samplePreviewActive = false
        restoredFromCache = false
        lastFetchFailed = false
        refreshNotice = nil
        cancelPlan()
        dismissResult()
        openedReceiptID = nil
        spent.removeAll()
    }

    /// The preview shows MusterKit's own labeled sample, so the two configurations can
    /// never drift apart.
    private static var samplePreviewSnapshot: CompanionSnapshot { .fixture }

    // Only the paired transport may establish a session or supply authenticated,
    // decrypted projections. A late callback from an old pairing cannot repopulate the UI.
    func startReportSession() -> UUID? {
        // A saved report is not a session, so it never blocks the transport from starting one.
        guard snapshot.connection != .fixture, reportSession == nil,
              !inFlight, !isAuthenticating else { return nil }
        let session = UUID()
        reportSession = session
        return session
    }

    func receiveVerifiedReport(
        session: UUID, metadata: PublishedReadingMetadata, payload: Data, now: Date,
        cacheProjection: Bool = true, restored: Bool = false
    ) async throws {
        guard reportSession == session, snapshot.connection != .fixture else {
            throw PublishedReadingError.unsupported
        }
        do {
            try reports.ingest(metadata, payload: payload, now: now)
        } catch {
            // The cached report stays on screen; the panel says the last check failed.
            lastFetchFailed = true
            throw error
        }
        lastFetchFailed = false
        refreshReportAges(at: now)
        restoredFromCache = restored
        // The saved copy is written before this returns, so a later read never finds a
        // report the phone has already replaced.
        if cacheProjection { _ = await snapshotCache.saveSnapshot(snapshot) }
    }

    /// Draws the saved copy of the last verified report, so the phone never opens empty.
    /// A damaged or foreign file reads as no cache at all.  The root view calls this
    /// once at launch.
    func restoreCachedSnapshot() async {
        guard snapshot.connection == .disconnected, reportSession == nil,
              !isAuthenticating, !inFlight else { return }
        let generation = reportGeneration
        guard let cached = await snapshotCache.loadSnapshot(), generation == reportGeneration,
              reportSession == nil, snapshot.connection == .disconnected else { return }
        snapshot = cached
        restoredFromCache = true
    }

    /// One owner-asked read, gated by the design's read budget.  A refused ask changes
    /// nothing but the notice.  This form runs only what the phone can do by itself; a
    /// paired transport answers through `refreshNow`.
    @discardableResult
    func refresh(_ kind: RefreshKind, at now: Date = Date()) async -> RefreshBudget.Decision {
        let decision = budgets.attempt(kind, at: now)
        guard decision.isAllowed else {
            refreshNotice = Self.refusedRefreshMessage(kind, nextAllowedAt: decision.nextAllowedAt)
            return decision
        }
        refreshNotice = nil
        await refreshLocally(kind, at: now)
        return decision
    }

    /// The pull-to-refresh entry point, on the main actor.  The loading flag stays set
    /// while a paired transport answers, so a panel can show that it is refreshing.
    func refreshNow(_ kind: RefreshKind) async {
        // One refresh at a time.  The flag is both the guard and the state: a second ask
        // while one runs would clear it under the first and let a third start.  The store
        // is on the main actor, so the check and the set cannot interleave.
        guard !refreshInFlight else { return }
        refreshInFlight = true
        defer { refreshInFlight = false }
        let now = Date()
        let decision = budgets.attempt(kind, at: now)
        guard decision.isAllowed else {
            refreshNotice = Self.refusedRefreshMessage(kind, nextAllowedAt: decision.nextAllowedAt)
            return
        }
        refreshNotice = nil
        guard let refreshHandler else {
            await refreshLocally(kind, at: now)
            return
        }
        isRefreshing = true
        defer { isRefreshing = false }
        await refreshHandler(kind)
    }

    /// Whether a refresh may start right now.  The read budget is not part of this: a
    /// refused ask still runs and answers through the refresh notice, so the owner can
    /// see when the next one is allowed.
    var canRefresh: Bool { !inFlight && !isAuthenticating && plan == nil && !refreshInFlight }

    private func refreshLocally(_ kind: RefreshKind, at now: Date) async {
        if let offer = snapshot.allOffers.first(where: { $0.id == kind.rawValue }) {
            await begin(offer)
        } else {
            refreshReportAges(at: now)
            refreshNotice = CompanionEngine.noBridge
        }
    }

    /// What one panel screen shows right now: its rows, its state and its banner.
    /// Built once per snapshot change, 30-second clock bucket and state flags, so a
    /// re-render does not rebuild the panel index.
    func presentation(for destination: PhoneDestination, at now: Date) -> PanelPresentation {
        let bucket = Int(now.timeIntervalSince1970 / 30)
        let flags = (isRefreshing ? 1 : 0) | (lastFetchFailed ? 2 : 0) | (restoredFromCache ? 4 : 0)
        if let cached = presentationCache[destination],
           cached.generation == snapshotGeneration, cached.bucket == bucket, cached.flags == flags {
            return cached.value
        }
        let made = PanelPresentation(
            rows: snapshot.rows(for: destination), isLoading: isRefreshing,
            lastFetchFailed: lastFetchFailed, restoredFromCache: restoredFromCache, now: now
        )
        presentationCache[destination] = CachedPresentation(
            generation: snapshotGeneration, bucket: bucket, flags: flags, value: made
        )
        return made
    }

    private static func refusedRefreshMessage(_ kind: RefreshKind, nextAllowedAt: Date?) -> String {
        guard let nextAllowedAt, let interval = kind.minimumInterval else {
            return "That check is not available yet."
        }
        return "Muster can ask again at " + ReadingClock.time(nextAllowedAt)
            + ".\u{00A0} This read runs at most once every " + String(Int(interval / 60)) + " minutes."
    }

    func refreshReportAges(at now: Date) {
        guard reportSession != nil else { return }
        snapshot = reports.snapshot(at: now)
    }

    private func resetReports() {
        reportGeneration = UUID()
        reportSession = nil
        reports = PublishedReadings()
    }

    func disconnect() async {
        guard await waitForArchive() else { return }
        guard !isAuthenticating, !inFlight else { return }
        archiveBusy = true
        defer { archiveBusy = false }
        resetReports()
        pairingDraft = ""
        snapshot = .disconnected
        samplePreviewActive = false
        restoredFromCache = false
        lastFetchFailed = false
        refreshNotice = nil
        cancelPlan()
        dismissResult()
        openedReceiptID = nil
        spent.removeAll()
        // The saved report is gone before this returns, so a relaunch cannot redraw the
        // view the owner just cleared.
        _ = await snapshotCache.removeSnapshot()
    }

    private func execute(_ reviewed: ActionPlan) async {
        guard plan == reviewed, !inFlight, !isAuthenticating,
              !reviewed.needsSecondTap || secondTapArmed else { return }
        guard await checkArchive() else {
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
            guard await commitArchive(archive) else {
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

        let submittedAt = Date()
        let (next, outcome) = CompanionEngine.apply(
            approval: approval, plan: reviewed, snapshot: snapshot, spent: &spent
        )
        let completedAt = Date()
        if let receipt {
            await finishRecordedAction(
                receipt, kind: kind, outcome: outcome, before: before, next: next,
                submittedAt: submittedAt, completedAt: completedAt
            )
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
        var receipt = ActionReceipt(
            binding: binding, title: plan.title, subjectID: plan.subjectID, source: .fixture, createdAt: startedAt,
            fixtureRetention: .recentHistory, target: plan.target, scope: plan.scope
        )
        // A quit during execution must reopen this action as unresolved. Only a
        // separately committed outcome may replace the original receipt.
        receipt.markOutcomeUnknown()
        return receipt
    }

    private func finishRecordedAction(
        _ pending: ActionReceipt, kind: ControlClass, outcome: ApplyOutcome,
        before: CompanionSnapshot, next: CompanionSnapshot, submittedAt: Date, completedAt: Date
    ) async {
        var archive = currentArchive
        var receipt = pending
        var next = next
        var waitsForReporter = false
        guard completedAt >= pending.createdAt else {
            openedReceiptID = pending.id
            return
        }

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
                archive.fixtureReporter = FixtureReporter(jobID: pending.id, completedAt: completedAt, state: state)
                // Keep the old report until a separately saved observation proves that a new report appeared.
                next.units = before.units
                next.history = before.history
                waitsForReporter = true
            } else if pending.offerID.hasPrefix("update/") || pending.offerID.hasPrefix("redeploy/") {
                // The sample executor has produced a result. The phone exposes it only
                // when checking the original submission, with the time recorded here.
                if completedAt >= submittedAt, receipt.recordFixtureOutcome(.submitted, at: submittedAt) {
                    archive.results[pending.id] = FixtureSubmissionResult(binding: pending.binding, completedAt: completedAt)
                }
                next.history = before.history
            } else {
                receipt.recordFixtureOutcome(.completed, at: completedAt)
            }
        case .refused:
            receipt.recordFixtureOutcome(.refused, at: completedAt)
        case .notKnown:
            openedReceiptID = pending.id
            return
        }

        guard let index = archive.receipts.firstIndex(where: { $0.id == pending.id }) else { return }
        archive.receipts[index] = receipt
        guard await commitArchive(archive) else {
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
        ReceiptArchive(
            receipts: receipts, fixtureReporter: fixtureReporter, submittedFixtureResults: submittedFixtureResults
        )
    }

    private func checkArchive() async -> Bool {
        guard let receiptArchiveURL, !archiveReadFailed else {
            resultText = Self.unreadableArchiveMessage(receiptArchiveURL)
            return false
        }
        do {
            guard try await readArchiveData(receiptArchiveURL) == persistedArchiveData else {
                throw ReceiptArchiveError.changed
            }
            return true
        } catch {
            archiveAccess = .blocked
            resultText = Self.unreadableArchiveMessage(receiptArchiveURL)
            return false
        }
    }

    private func commitArchive(_ archive: ReceiptArchive) async -> Bool {
        guard await checkArchive(), let receiptArchiveURL else { return false }
        let archive = Self.retainingRecentFixtureReceipts(in: archive)
        do {
            let data = try await writeArchiveData(archive, to: receiptArchiveURL)
            persistedArchiveData = data
            receipts = archive.receipts
            fixtureReporter = archive.fixtureReporter
            submittedFixtureResults = archive.results
            archiveRevision &+= 1
            return true
        } catch {
            resultText = "Muster could not save \(receiptArchiveURL.lastPathComponent)."
            return false
        }
    }

    /// The search text of the current snapshot, built once per snapshot instead of once
    /// per keystroke.
    var searchIndex: SnapshotSearchIndex {
        if let cached = cachedSearchIndex, cached.generation == snapshotGeneration { return cached.index }
        let made = SnapshotSearchIndex(snapshot)
        cachedSearchIndex = (snapshotGeneration, made)
        return made
    }

    nonisolated private static func readArchive(at url: URL) throws -> Data? {
        do {
            return try Data(contentsOf: url)
        } catch where archiveIsMissing(error) {
            return nil
        }
    }

    private static func decodeArchive(_ data: Data) throws -> ReceiptArchive {
        var archive = try JSONDecoder().decode(ReceiptArchive.self, from: data)
        let ids = Set(archive.receipts.map(\.id))
        guard !ids.contains(""), ids.count == archive.receipts.count else { throw ReceiptArchiveError.invalid }
        if let reporter = archive.fixtureReporter {
            guard archive.receipts.contains(where: {
                $0.id == reporter.jobID && $0.source == .fixture && $0.offerID == reporterRestartOffer
                    && ($0.outcome == .unknown || $0.outcome == .completed)
            }) else { throw ReceiptArchiveError.invalid }
        }
        let submitted = Dictionary(uniqueKeysWithValues: archive.receipts.filter {
            $0.source == .fixture && $0.outcome == .submitted
        }.map { ($0.id, $0) })
        guard archive.submittedFixtureJobs?.isSubset(of: submitted.keys) != false else {
            throw ReceiptArchiveError.invalid
        }
        archive.submittedFixtureJobs = nil
        for (id, result) in archive.results {
            guard let receipt = submitted[id], result.binding == receipt.binding else { throw ReceiptArchiveError.invalid }
            if !matchesSubmission(result, receipt: receipt) {
                archive.results.removeValue(forKey: id)
            }
        }
        for index in archive.receipts.indices {
            let receipt = archive.receipts[index]
            if submitted[receipt.id] != nil && archive.results[receipt.id] == nil {
                archive.receipts[index].markOutcomeUnknown()
            }
        }
        return retainingRecentFixtureReceipts(in: archive)
    }

    private static func matchesSubmission(_ result: FixtureSubmissionResult, receipt: ActionReceipt) -> Bool {
        guard result.binding == receipt.binding, let acknowledgedAt = receipt.reportedResultAt else { return false }
        return acknowledgedAt >= receipt.createdAt && result.completedAt >= acknowledgedAt
    }

    private static func retainingRecentFixtureReceipts(in archive: ReceiptArchive) -> ReceiptArchive {
        var archive = archive
        let proofID = latestReporterProof(in: archive.receipts)?.id
        let reporterID = archive.fixtureReporter?.jobID
        var remaining = 100
        archive.receipts = archive.receipts.filter { receipt in
            if receipt.source == .host || receipt.fixtureRetention != .recentHistory
                || receipt.isPending || awaitsReporterObservation(receipt)
                || receipt.id == proofID || receipt.id == reporterID {
                return true
            }
            guard remaining > 0 else { return false }
            remaining -= 1
            return true
        }
        return archive
    }

    private static func awaitsReporterObservation(_ receipt: ActionReceipt) -> Bool {
        receipt.source == .fixture && receipt.offerID == reporterRestartOffer
            && receipt.outcome == .completed && receipt.observation == nil
    }

    private static func latestReporterProof(in receipts: [ActionReceipt]) -> ActionReceipt? {
        receipts.filter { $0.source == .fixture && $0.offerID == reporterRestartOffer && $0.observation != nil }
            .max { ($0.observation?.observedAt ?? .distantPast) < ($1.observation?.observedAt ?? .distantPast) }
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
        if let observation = Self.latestReporterProof(in: reporterReceipts)?.observation {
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
    private static func archiveReadIsDenied(_ error: Error) -> Bool {
        let error = error as NSError
        if error.domain == NSPOSIXErrorDomain {
            return [Int(POSIXErrorCode.EACCES.rawValue), Int(POSIXErrorCode.EPERM.rawValue)].contains(error.code)
        }
        return error.domain == NSCocoaErrorDomain && error.code == CocoaError.fileReadNoPermission.rawValue
    }

    nonisolated private static func archiveIsMissing(_ error: Error) -> Bool {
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

