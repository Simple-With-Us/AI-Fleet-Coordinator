import Foundation
import MusterKit

#if DEBUG
/// Mutable state a harness closure shares with the store.  The store reads and writes the
/// archive off the main actor, so a closure it holds must be sendable.
final class Box<Value>: @unchecked Sendable {
    var value: Value
    init(_ value: Value) { self.value = value }
}

/// Runs in separate processes so relaunch tests must recover from the actual receipt archive.
@main
struct CompanionStoreHarness {
    private static let reporterOffer = "unit/unit-status/restart"
    private static let updateOffer = "update/update-cli"
    private static let redeployOffer = "redeploy/unit-app"

    @MainActor
    static func main() async throws {
        let arguments = CommandLine.arguments
        guard arguments.count == 4, let defaults = UserDefaults(suiteName: arguments[2]) else {
            fatalError("Run using the harness script.")
        }
        let archive = URL(fileURLWithPath: arguments[3])
        let store = CompanionStore(defaults: defaults, receiptArchiveURL: archive)
        switch arguments[1] {
        case "prepare":
            await prepare(store)
            expect(FileManager.default.fileExists(atPath: arguments[3]), "The process wrote its receipt archive.")
        case "recover": try await recover(store, archive: archive)
        case "verify":
            await verify(store)
        case "archive-prepare":
            try await prepareArchiveFailures(defaults, in: archive.deletingLastPathComponent())
        case "archive-recover":
            await recoverArchiveFailures(defaults, in: archive.deletingLastPathComponent())
        case "archive-unlock":
            try await recoverLockedArchive(defaults, in: archive.deletingLastPathComponent())
        case "retention-prepare":
            try await prepareRetentionAndUpgrade(defaults, in: archive.deletingLastPathComponent())
        case "retention-recover":
            try await recoverRetentionAndUpgrade(defaults, in: archive.deletingLastPathComponent())
            defaults.removePersistentDomain(forName: arguments[2])
        default: fatalError("Unknown harness phase.")
        }
        print("CompanionStore \(arguments[1]): passed")
    }

    @MainActor
    private static func prepare(_ store: CompanionStore) async {
        expect(store.receipts.isEmpty, "Uses a fresh receipt archive.")
        await store.disconnect()
        store.pairingDraft = "wrong code"
        expect(store.pairFixture() != nil && store.snapshot.connection == .disconnected, "Rejects a wrong fixture code.")
        pair(store)

        let restart = offer(reporterOffer, from: store)
        await store.begin(restart)
        guard let reviewed = store.plan, let first = store.beginAuthentication(for: reviewed) else {
            fatalError("Cannot begin the first biometric session.")
        }
        store.cancelPlan()
        await store.begin(offer(updateOffer, from: store))
        expect(store.plan == reviewed, "An authenticating plan cannot be replaced or cancelled.")
        await store.finishAuthentication(for: reviewed, session: first, approved: false)
        store.cancelPlan()

        await store.begin(restart)
        guard let nextPlan = store.plan, let second = store.beginAuthentication(for: nextPlan) else {
            fatalError("Cannot begin the second biometric session.")
        }
        await store.finishAuthentication(for: reviewed, session: first, approved: true)
        expect(store.plan == nextPlan && store.isAuthenticating && store.receipts.isEmpty,
               "An old biometric callback cannot approve a new session, even for the same plan.")
        await store.finishAuthentication(for: nextPlan, session: second, approved: false)
        store.cancelPlan()

        await store.begin(restart)
        guard let backgroundPlan = store.plan, let backgroundSession = store.beginAuthentication(for: backgroundPlan) else {
            fatalError("Cannot begin the background interruption test.")
        }
        store.invalidateApprovalForBackground()
        await store.finishAuthentication(for: backgroundPlan, session: backgroundSession, approved: true)
        expect(!store.isAuthenticating && store.plan == nil && store.receipts.isEmpty,
               "A late approval cannot execute after the app entered the background.")

        let oldReport = timer(store).observation
        let historyBefore = store.snapshot.history
        await store.begin(restart)
        await store.approve()
        let interrupted = receipt(reporterOffer, from: store)
        expect(interrupted.target == reviewed.target && interrupted.scope == reviewed.scope
               && interrupted.subjectID == timer(store).id, "Receipt binds the reviewed unit, scope and stable reading ID.")
        expect(interrupted.outcome == .unknown && interrupted.observation == nil, "Simulates a lost command result.")
        expect(store.openedReceiptID == interrupted.id, "The original receipt opens after interruption.")
        expect(timer(store).observation == oldReport, "The restart keeps the previous observation.")
        expect(timer(store).recovery == .waitingForReport, "The stale report stays visibly unresolved.")
        expect(store.snapshot.history == historyBefore, "Temporary fixture audit rows do not imply completion.")
        await store.checkUnit(for: interrupted.id)
        expect(timer(store).observation == oldReport, "A fresh check is unavailable while the fixture result is unresolved.")

        await store.begin(restart)
        expect(store.receipts.count == 1 && store.plan == nil && store.openedReceiptID == interrupted.id,
               "Repeated restart opens the existing receipt and cannot submit again.")

        await store.begin(offer(updateOffer, from: store))
        await store.approve()
        expect(receipt(updateOffer, from: store).outcome == .submitted, "Update is submitted without claiming completion.")

        await store.begin(offer(redeployOffer, from: store))
        await store.approve()
        expect(store.secondTapArmed && store.plan != nil && store.receipts.count == 2,
               "Redeploy requires a second confirmation.")
        await store.approve()
        expect(receipt(redeployOffer, from: store).outcome == .submitted, "Redeploy is submitted after confirmation.")
    }

    @MainActor
    private static func recover(_ store: CompanionStore, archive: URL) async throws {
        let interrupted = receipt(reporterOffer, from: store)
        let submittedUpdate = receipt(updateOffer, from: store)
        let submittedRedeploy = receipt(redeployOffer, from: store)
        expect(interrupted.target == "sample-reporting.timer" && interrupted.scope == "User"
               && interrupted.matches("sample-reporting.timer User"), "Reviewed details survive a relaunch and are searchable.")
        expect(submittedUpdate.subjectID == "update-cli" && submittedUpdate.target == "Fleet CLI Update"
               && submittedUpdate.scope == "Server CLI", "The update target is independent of its offer path.")
        let restoredGeneration = timer(store).observation?.generation
        expect(interrupted.outcome == .unknown && timer(store).recovery == .waitingForReport,
               "Relaunch restores the interrupted action and report context.")
        expect(submittedUpdate.outcome == .submitted && submittedRedeploy.outcome == .submitted,
               "Relaunch restores both submitted operations.")

        await store.disconnect()
        expect(store.snapshot.connection == .disconnected && receipt(reporterOffer, from: store) == interrupted,
               "An action receipt is readable while disconnected.")
        await store.checkStatus(for: interrupted.id)
        expect(receipt(reporterOffer, from: store) == interrupted, "Offline status cannot synthesize a result.")
        pair(store)
        let oldReport = timer(store).observation
        expect(oldReport?.generation == restoredGeneration && oldReport?.isCurrent(at: .now) == false,
               "Re-pairing still shows the stale fixture generation.")

        await store.checkStatus(for: "unknown-request")
        expect(receipt(reporterOffer, from: store) == interrupted, "A mismatched request ID cannot settle the action.")
        await store.checkStatus(for: interrupted.id)
        let completed = receipt(reporterOffer, from: store)
        expect(completed.id == interrupted.id && completed.outcome == .completed, "Same request ID receives the result.")
        expect(completed.observation == nil && timer(store).observation == oldReport,
               "Command completion does not make the old observation fresh.")
        expect(store.needsFollowUp(completed), "The resolved command remains actionable without fresh proof.")
        store.openedReceiptID = nil
        await store.begin(offer(reporterOffer, from: store))
        expect(store.plan == nil && store.openedReceiptID == completed.id && store.receipts.count == 3,
               "Restart must reopen a completed receipt until the separate observation is attached.")

        await store.checkUnit(for: completed.id)
        let observed = receipt(reporterOffer, from: store)
        expect(observed.id == completed.id && observed.observation?.state == .running,
               "An independent unit read attaches to the original receipt.")
        expect(timer(store).recovery == nil && timer(store).observation?.generation != oldReport?.generation,
               "A fresh generation appears only after the independent read.")
        expect(timer(store).observation?.validFor == 45 * 60, "The new report retains the reporter validity window.")
        expect(!store.needsFollowUp(observed), "The repaired item leaves the follow-up queue.")

        let hostResults = try JSONDecoder().decode(ReceiptProbe.self, from: Data(contentsOf: archive))
            .submittedFixtureResults ?? [:]
        for submitted in [submittedUpdate, submittedRedeploy] {
            guard let completion = hostResults[submitted.id] else {
                fatalError("The submitted fixture host result was not saved.")
            }
            await store.checkStatus(for: submitted.id)
            let settled = receipt(submitted.offerID, from: store)
            expect(settled.id == submitted.id && settled.outcome == .completed && settled.observation == nil,
                   "A submitted action settles on its original ID without inventing target proof.")
            expect(settled.reportedResultAt == completion.completedAt,
                   "Check Status retains the original fixture completion time across process relaunch.")
        }

        await store.begin(offer("unit/unit-status/logs", from: store))
        await store.approve()
        expect(store.ephemeral?.contains("Fixture log") == true, "Sensitive log text is transiently visible.")
        expect(store.receipts.count == 4, "Status and evidence reads never launch duplicate operations.")
    }

    @MainActor
    private static func verify(_ store: CompanionStore) async {
        let proved = receipt(reporterOffer, from: store)
        expect(proved.outcome == .completed && proved.observation?.generation == timer(store).observation?.generation,
               "A further relaunch preserves the receipt and exact observed generation.")
        expect(store.ephemeral == nil && store.resultText == nil, "Raw log text does not survive process relaunch.")
        expect(store.receipts.count == 4, "Only the original actions and log read have receipts.")
        expect(receipt(updateOffer, from: store).outcome == .completed && receipt(redeployOffer, from: store).outcome == .completed,
               "The two completed submitted actions remain in history.")
        await verifyReportSession(store)
    }

    @MainActor
    private static func verifyReportSession(_ store: CompanionStore) async {
        await store.disconnect()
        let timestamp = "2026-12-17T12:00:00Z"
        guard let session = store.startReportSession(), let time = ISO8601DateFormatter().date(from: timestamp) else {
            fatalError("Cannot start the isolated report session.")
        }
        let metadata = PublishedReadingMetadata(
            host: "server", source: "server-status", schema: 1, collectedAt: time, publishedAt: time
        )
        let payload = Data("""
        {"schemaVersion":1,"tool":"fleet-server-status","generatedAt":"\(timestamp)",
         "services":[{"unit":"sample.timer","scope":"user","activeState":"active","subState":"waiting"}]}
        """.utf8)

        do {
            try await store.receiveVerifiedReport(session: session, metadata: metadata, payload: payload, now: time)
        } catch {
            fatalError("The paired report session refused its valid server projection.")
        }
        expect(store.snapshot.connection == .reported && store.snapshot.units.contains { $0.title == "sample.timer" },
               "The active report session displays its direct server projection.")
        let inventory = PublishedReadingMetadata(
            host: "server", source: "server-seat-inventory", schema: 1, collectedAt: time, publishedAt: time
        )
        let items = Data("""
        {"contract":"muster-seat-inventory/1","generatedAt":"\(timestamp)","platform":"sample","seats":[
          {"seat":"A","kind":"engine","holder":"server","installed":true,"version":"1.0"},
          {"seat":"B","kind":"engine","holder":"server","installed":false}
        ]}
        """.utf8)
        do {
            try await store.receiveVerifiedReport(session: session, metadata: inventory, payload: items, now: time)
        } catch {
            fatalError("The active report session rejected a valid inventory.")
        }
        let observations = store.snapshot.seatEvidence
        expect(store.snapshot.showsInventoryOnly && observations.count == 2 && store.snapshot.grid.isEmpty,
               "Reported inventory populates the comparison without manufacturing a Mac compliance verdict.")
        expect(observations.allSatisfy { $0.verifiedCount(at: time) == 0 } && store.snapshot.allOffers.isEmpty,
               "An installation cannot count as proof or authorize a control.")
        await store.disconnect()
        expect(store.snapshot.seatEvidence.isEmpty, "A disconnected report session leaves no inventory behind.")
        do {
            try await store.receiveVerifiedReport(session: session, metadata: metadata, payload: payload, now: time)
            fatalError("A disconnected report session accepted a late report.")
        } catch PublishedReadingError.unsupported {
            expect(store.snapshot.connection == .disconnected && store.snapshot.units.isEmpty,
                   "A late report cannot repopulate the disconnected UI.")
        } catch {
            fatalError("The old report session must be rejected before report processing.")
        }
    }

    @MainActor
    private static func offer(_ id: String, from store: CompanionStore) -> ControlOffer {
        guard let offer = store.snapshot.allOffers.first(where: { $0.id == id }) else {
            fatalError("Missing fixture offer \(id).")
        }
        return offer
    }

    private static let bridgeRestart = "service/svc-bridge/restart"

    private struct ReceiptProbe: Codable {
        struct Reporter: Codable {
            let jobID: String
            let completedAt: Date
            let state: ActionObservation.State
        }

        struct Submission: Codable {
            let binding: ActionReceiptBinding
            let completedAt: Date
        }

        let receipts: [ActionReceipt]
        var fixtureReporter: Reporter?
        var submittedFixtureResults: [String: Submission]?
        var submittedFixtureJobs: Set<String>?
    }

    @MainActor
    private static func prepareArchiveFailures(_ defaults: UserDefaults, in directory: URL) async throws {
        let malformed = Data("invalid fixture receipt file".utf8)
        let corruptURL = directory.appendingPathComponent("corrupt-receipts.json")
        try malformed.write(to: corruptURL, options: .atomic)
        let corrupt = CompanionStore(defaults: defaults, receiptArchiveURL: corruptURL)
        let original = corrupt.snapshot
        await corrupt.begin(offer(bridgeRestart, from: corrupt))
        await corrupt.approve()
        expect(corrupt.plan == nil && corrupt.receipts.isEmpty && corrupt.snapshot == original,
               "An invalid receipt archive prevents plan review and fixture changes.")
        expect(corrupt.resultText?.contains(corruptURL.lastPathComponent) == true
               && corrupt.resultText?.contains(directory.path) == false,
               "The diagnostic identifies only the archive's filename.")
        let preserved = try Data(contentsOf: corruptURL)
        expect(preserved == malformed, "The malformed archive is preserved.")
        try writeProbe(ReceiptProbe(receipts: []), to: corruptURL)
        await corrupt.recoverInitialReceiptArchive()
        expect(corrupt.receiptStorageWarning != nil, "Foreground recovery cannot adopt a replacement for a malformed launch archive.")

        let unreadableURL = directory.appendingPathComponent("unreadable-receipts.json")
        try FileManager.default.createDirectory(at: unreadableURL, withIntermediateDirectories: false)
        let unreadable = CompanionStore(defaults: defaults, receiptArchiveURL: unreadableURL)
        await unreadable.begin(offer(bridgeRestart, from: unreadable))
        expect(unreadable.plan == nil && unreadable.resultText?.contains(unreadableURL.lastPathComponent) == true,
               "A nonmissing receipt read error locks action controls.")

        let unavailable = CompanionStore(defaults: defaults, receiptArchiveURL: nil)
        await unavailable.begin(offer(bridgeRestart, from: unavailable))
        expect(unavailable.plan == nil && unavailable.resultText != nil, "A missing archive location locks actions.")

        let changedURL = directory.appendingPathComponent("changed-receipts.json")
        let changed = CompanionStore(defaults: defaults, receiptArchiveURL: changedURL)
        let beforeChange = changed.snapshot
        await changed.begin(offer(bridgeRestart, from: changed))
        guard let reviewed = changed.plan, let token = changed.beginAuthentication(for: reviewed) else {
            fatalError("The initial archive permits plan review and exact-plan authentication.")
        }
        try malformed.write(to: changedURL, options: .atomic)
        await changed.finishAuthentication(for: reviewed, session: token, approved: true)
        expect(changed.plan == nil && changed.receipts.isEmpty && changed.snapshot == beforeChange,
               "Execution rechecks the archive after authentication and preserves the fixture.")
        let unmodified = try Data(contentsOf: changedURL)
        expect(unmodified == malformed, "Execution preserves the changed file.")
        try writeProbe(ReceiptProbe(receipts: []), to: changedURL)
        await changed.recoverInitialReceiptArchive()
        await changed.begin(offer(bridgeRestart, from: changed))
        expect(changed.plan == nil && changed.receiptStorageWarning != nil,
               "Foreground recovery cannot adopt an externally changed archive after an initial successful read.")

        let initialFailureURL = directory.appendingPathComponent("initial-write-failure.json")
        let noWrite = CompanionStore(defaults: defaults, receiptArchiveURL: initialFailureURL, writeReceiptArchive: { _, _ in
            throw CocoaError(.fileWriteOutOfSpace)
        })
        let beforeFailedSave = noWrite.snapshot
        await noWrite.begin(offer(bridgeRestart, from: noWrite))
        await noWrite.approve()
        expect(noWrite.receipts.isEmpty && noWrite.snapshot == beforeFailedSave
               && noWrite.resultText?.contains("did not run") == true,
               "A failure to persist the original request prevents any fixture effect.")
        expect(!FileManager.default.fileExists(atPath: initialFailureURL.path), "No unsuccessful write is treated as durable.")

        let refusedURL = directory.appendingPathComponent("refused-receipts.json")
        let refused = CompanionStore(defaults: defaults, receiptArchiveURL: refusedURL)
        await refused.begin(offer(bridgeRestart, from: refused))
        guard let plan = refused.plan, let index = refused.snapshot.services.firstIndex(where: { $0.id == "svc-bridge" }) else {
            fatalError("The mutating sample has a review and a service.")
        }
        refused.snapshot.services[index].detail = "State changed after review"
        let beforeRefusal = refused.snapshot
        await refused.approve()
        let recordedRefusal = receipt(bridgeRestart, from: refused)
        expect(recordedRefusal.outcome == .refused && !recordedRefusal.isPending
               && recordedRefusal.binding.planHash == plan.planHash && refused.snapshot == beforeRefusal,
               "A refused mutation preserves its approved binding and has no effect.")

        let finalFailureURL = directory.appendingPathComponent("final-write-failure.json")
        let stagedID = Box<String?>(nil)
        let finalFailure = CompanionStore(defaults: defaults, receiptArchiveURL: finalFailureURL, writeReceiptArchive: { data, url in
            let candidate = try JSONDecoder().decode(ReceiptProbe.self, from: data).receipts
            guard let receipt = candidate.first, candidate.count == 1 else {
                fatalError("The original and final writes must use exactly one receipt.")
            }
            if let recorded = stagedID.value {
                expect(receipt.id == recorded && receipt.outcome == .completed,
                       "The engine produced a terminal result on the original ID.")
                throw CocoaError(.fileWriteOutOfSpace)
            }
            expect(receipt.outcome == .unknown, "Before the effect the original outcome is durably unresolved.")
            stagedID.value = receipt.id
            try data.write(to: url, options: .atomic)
        })
        let beforeFinalLoss = finalFailure.snapshot
        await finalFailure.begin(offer(bridgeRestart, from: finalFailure))
        await finalFailure.approve()
        let unresolved = receipt(bridgeRestart, from: finalFailure)
        expect(unresolved.id == stagedID.value && unresolved.outcome == .unknown && finalFailure.snapshot == beforeFinalLoss,
               "A lost final write preserves the original unresolved ID and publishes no success.")
        expect(finalFailure.resultText?.contains("outcome remains unknown") == true,
               "A lost final write explains the uncertain result.")
        await finalFailure.begin(offer(bridgeRestart, from: finalFailure))
        expect(finalFailure.plan == nil && finalFailure.openedReceiptID == unresolved.id,
               "A retry opens the unresolved receipt without sending a second command.")
    }

    @MainActor
    private static func recoverArchiveFailures(_ defaults: UserDefaults, in directory: URL) async {
        let refusedURL = directory.appendingPathComponent("refused-receipts.json")
        let refused = CompanionStore(defaults: defaults, receiptArchiveURL: refusedURL)
        expect(receipt(bridgeRestart, from: refused).outcome == .refused, "A committed refusal stays refused after relaunch.")
        let lostURL = directory.appendingPathComponent("final-write-failure.json")
        let missingFinal = CompanionStore(defaults: defaults, receiptArchiveURL: lostURL)
        let unresolved = receipt(bridgeRestart, from: missingFinal)
        expect(unresolved.outcome == .unknown && unresolved.reportedResultAt == nil && unresolved.observation == nil,
               "Relaunch preserves only the original pending receipt when the final write was lost.")
        expect(!missingFinal.canCheckStatus(unresolved), "Recovery cannot invent a result for the pending receipt.")
        await missingFinal.begin(offer(bridgeRestart, from: missingFinal))
        expect(missingFinal.plan == nil && missingFinal.openedReceiptID == unresolved.id && missingFinal.receipts.count == 1,
               "Relaunch quarantines the same action and cannot issue a retry.")
    }

    @MainActor
    private static func recoverLockedArchive(_ defaults: UserDefaults, in directory: URL) async throws {
        let url = directory.appendingPathComponent("protected-receipts.json")
        let started = Date(timeIntervalSince1970: 1_700_000_000)
        let pending = sampleReceipt("protected-pending", offerID: reporterOffer, outcome: .unknown, at: started)
        let reporter = ReceiptProbe.Reporter(jobID: pending.id, completedAt: started.addingTimeInterval(1), state: .running)
        try writeProbe(ReceiptProbe(receipts: [pending], fixtureReporter: reporter), to: url)
        let original = try Data(contentsOf: url)

        let locked = Box(true)
        let store = CompanionStore(defaults: defaults, receiptArchiveURL: url, readReceiptArchive: { path in
            if locked.value { throw CocoaError(.fileReadNoPermission) }
            return try Data(contentsOf: path)
        })
        await store.begin(offer(reporterOffer, from: store))
        await store.recoverInitialReceiptArchive()
        expect(store.receipts.isEmpty && store.plan == nil && store.receiptStorageWarning != nil,
               "A still-locked launch archive cannot authorize an action.")

        locked.value = false
        await store.recoverInitialReceiptArchive()
        expect(store.receipts == [pending] && store.receiptStorageWarning == nil && store.resultText == nil,
               "Unlock hydrates the original archive and removes the launch warning.")
        expect(timer(store).recovery == .waitingForReport && store.canCheckStatus(pending),
               "Unlock restores the original pending fixture and the result lookup for its exact ID.")
        await store.begin(offer(reporterOffer, from: store))
        expect(store.plan == nil && store.openedReceiptID == pending.id,
               "The recovered pending action opens its original receipt and cannot run again.")
        let unchanged = try Data(contentsOf: url)
        expect(unchanged == original, "Foreground recovery leaves the on-disk archive untouched.")

        let vanishedURL = directory.appendingPathComponent("vanished-receipts.json")
        let firstRead = Box(true)
        let vanished = CompanionStore(defaults: defaults, receiptArchiveURL: vanishedURL, readReceiptArchive: { _ in
            if firstRead.value {
                firstRead.value = false
                throw CocoaError(.fileReadNoPermission)
            }
            return nil
        })
        await vanished.recoverInitialReceiptArchive()
        await vanished.begin(offer(bridgeRestart, from: vanished))
        expect(vanished.plan == nil && vanished.receiptStorageWarning != nil,
               "An archive absent after denied launch access cannot be treated as fresh.")
    }


    @MainActor
    private static func prepareRetentionAndUpgrade(_ defaults: UserDefaults, in directory: URL) async throws {
        let start = Date(timeIntervalSince1970: 1_700_000_000)
        let acknowledgedAt = start.addingTimeInterval(1)
        let completedAt = start.addingTimeInterval(2)
        let retentionURL = directory.appendingPathComponent("retention-receipts.json")

        let closed = (0..<105).map {
            sampleReceipt(
                "closed-\($0)", offerID: bridgeRestart, outcome: .completed, at: start, fixtureRetention: .recentHistory
            )
        }
        let legacyClosed = (0..<105).map {
            sampleReceipt("legacy-closed-\($0)", offerID: bridgeRestart, outcome: .completed, at: start)
        }
        let open = sampleReceipt(
            "open-fixture", offerID: redeployOffer, outcome: .inFlight, at: start, fixtureRetention: .recentHistory
        )
        let unknown = sampleReceipt(
            "unknown-fixture", offerID: updateOffer, outcome: .unknown, at: start, fixtureRetention: .recentHistory
        )
        var submitted = sampleReceipt(
            "saved-submission", offerID: redeployOffer, outcome: .inFlight, at: start, fixtureRetention: .recentHistory
        )
        expect(submitted.recordFixtureOutcome(.submitted, at: acknowledgedAt), "Seed includes a pending submitted receipt.")
        let result = ReceiptProbe.Submission(binding: submitted.binding, completedAt: completedAt)
        let host = sampleReceipt(
            "host-evidence", offerID: bridgeRestart, outcome: .completed, source: .host, at: start,
            fixtureRetention: .recentHistory
        )
        let followUp = sampleReceipt(
            "reporter-follow-up", offerID: reporterOffer, outcome: .completed, at: start, fixtureRetention: .recentHistory
        )
        let reporter = ReceiptProbe.Reporter(jobID: followUp.id, completedAt: start, state: .running)
        let earlierFollowUp = sampleReceipt(
            "earlier-report-without-proof", offerID: reporterOffer, outcome: .completed, at: start,
            fixtureRetention: .recentHistory
        )
        let olderProof = reporterProof("older-proof", at: start, observedAt: completedAt)
        let latestProof = reporterProof("latest-proof", at: start, observedAt: completedAt.addingTimeInterval(1))

        let archive = ReceiptProbe(
            receipts: legacyClosed + closed + [open, unknown, submitted, host, followUp, olderProof, latestProof, earlierFollowUp],
            fixtureReporter: reporter, submittedFixtureResults: [submitted.id: result], submittedFixtureJobs: nil
        )
        try writeProbe(archive, to: retentionURL)
        let retained = CompanionStore(defaults: defaults, receiptArchiveURL: retentionURL)
        expect(retained.receipts.count == 212, "The cap applies to eligible closed fixtures and preserves all other receipts.")
        expect(retained.receipts.filter { $0.id.hasPrefix("legacy-closed-") } == legacyClosed,
               "More than 100 unmarked legacy fixtures remain intact and use none of the eligible window.")
        expect(host.fixtureRetention == nil && retained.receipts.contains(host), "Host evidence stays outside fixture retention.")
        expect(retained.receipts.contains(open) && retained.receipts.contains(unknown),
               "Eligible receipts are protected while their outcomes are unresolved.")
        expect(retained.receipts.contains { $0.id == latestProof.id } && !retained.receipts.contains { $0.id == olderProof.id },
               "The most recent reporter observation is retained even beyond the ordinary fixture limit.")
        expect(timer(retained).observation?.generation == latestProof.id,
               "Reload restores the reporter proof with the latest observation timestamp.")
        expect(retained.needsFollowUp(followUp) && retained.canCheckUnit(followUp), "The unresolved reporter follow-up is preserved.")
        expect(retained.receipts.contains(earlierFollowUp), "Past reporter actions without proof also stay in the archive.")
        expect(retained.canCheckStatus(submitted), "A submitted result is retained with its original receipt.")

        let history = retained.snapshot.history
        await retained.begin(offer(bridgeRestart, from: retained))
        await retained.approve()
        expect(Array(retained.snapshot.history.dropFirst()) == history, "Retention does not trim the engine audit rows.")
        expect(retained.receipts.first?.fixtureRetention == .recentHistory,
               "A newly generated fixture receipt is explicitly marked for retention.")
        expect(retained.receipts.count == 212 && !retained.receipts.contains { $0.id == "closed-99" },
               "New terminal receipts rotate older ordinary fixtures out of the committed history.")
        let persisted = try JSONDecoder().decode(ReceiptProbe.self, from: Data(contentsOf: retentionURL))
        expect(persisted.receipts == retained.receipts && persisted.submittedFixtureResults?[submitted.id]?.binding == submitted.binding,
               "The bounded archive is durable and still carries the original submitted job.")

        let legacyURL = directory.appendingPathComponent("legacy-submitted.json")
        var legacySubmitted = sampleReceipt(submitted.id, offerID: redeployOffer, outcome: .inFlight, at: start)
        expect(legacySubmitted.recordFixtureOutcome(.submitted, at: acknowledgedAt), "Seed includes an unmarked legacy submission.")
        let legacy = ReceiptProbe(
            receipts: [legacySubmitted], fixtureReporter: nil, submittedFixtureResults: nil, submittedFixtureJobs: [submitted.id]
        )
        try writeProbe(legacy, to: legacyURL)
        let upgraded = CompanionStore(defaults: defaults, receiptArchiveURL: legacyURL)
        let ambiguous = receipt(redeployOffer, from: upgraded)
        expect(ambiguous.id == submitted.id && ambiguous.outcome == .unknown
               && ambiguous.fixtureRetention == nil && ambiguous.reportedResultAt == acknowledgedAt
               && !upgraded.canCheckStatus(ambiguous),
               "An old submitted ID without a matching result remains unknown and retains its acknowledgement.")
        await upgraded.checkStatus(for: ambiguous.id)
        await upgraded.begin(offer(redeployOffer, from: upgraded))
        expect(upgraded.plan == nil && upgraded.openedReceiptID == ambiguous.id, "An old pending submission cannot be retried.")
        await upgraded.begin(offer(bridgeRestart, from: upgraded))
        await upgraded.approve()
        let rewritten = try JSONDecoder().decode(ReceiptProbe.self, from: Data(contentsOf: legacyURL))
        expect(rewritten.submittedFixtureJobs == nil && rewritten.receipts.contains(ambiguous),
               "An unrelated successful write persists the upgrade without dropping the unresolved receipt.")

        let clockURL = directory.appendingPathComponent("submission-clock.json")
        var earlier = sampleReceipt("backward-result", offerID: updateOffer, outcome: .inFlight, at: start)
        expect(earlier.recordFixtureOutcome(.submitted, at: acknowledgedAt), "Clock test starts with a submitted action.")
        try writeProbe(ReceiptProbe(
            receipts: [submitted, earlier], fixtureReporter: nil,
            submittedFixtureResults: [
                submitted.id: ReceiptProbe.Submission(binding: submitted.binding, completedAt: acknowledgedAt),
                earlier.id: ReceiptProbe.Submission(binding: earlier.binding, completedAt: start),
            ],
            submittedFixtureJobs: nil
        ), to: clockURL)
        let clocks = CompanionStore(defaults: defaults, receiptArchiveURL: clockURL)
        await clocks.checkStatus(for: earlier.id)
        expect(receipt(updateOffer, from: clocks).outcome == .unknown
               && receipt(updateOffer, from: clocks).reportedResultAt == acknowledgedAt,
               "A backward clock cannot create a completion or rewrite the acknowledgement.")
        await clocks.checkStatus(for: submitted.id)
        expect(receipt(redeployOffer, from: clocks).outcome == .completed
               && receipt(redeployOffer, from: clocks).reportedResultAt == acknowledgedAt,
               "An equal clock tick settles a matching fixture result without inventing a later time.")

        let mismatchURL = directory.appendingPathComponent("mismatched-submission.json")
        try writeProbe(ReceiptProbe(
            receipts: [submitted], fixtureReporter: nil,
            submittedFixtureResults: [
                submitted.id: ReceiptProbe.Submission(binding: earlier.binding, completedAt: completedAt),
            ], submittedFixtureJobs: nil
        ), to: mismatchURL)
        let mismatch = CompanionStore(defaults: defaults, receiptArchiveURL: mismatchURL)
        await mismatch.checkStatus(for: submitted.id)
        expect(mismatch.receiptStorageWarning != nil && mismatch.receipts.isEmpty,
               "A result bound to a different request fails closed.")
    }

    @MainActor
    private static func recoverRetentionAndUpgrade(_ defaults: UserDefaults, in directory: URL) async throws {
        let retainedURL = directory.appendingPathComponent("retention-receipts.json")
        let retained = CompanionStore(defaults: defaults, receiptArchiveURL: retainedURL)
        expect(retained.receipts.count == 212 && timer(retained).observation?.generation == "latest-proof",
               "Relaunch preserves the capped fixture history and the pinned reporter proof.")
        expect(retained.receipts.filter { $0.id.hasPrefix("legacy-closed-") && $0.fixtureRetention == nil }.count == 105,
               "Relaunch preserves every legacy receipt without opting it into trimming.")
        let bound = try JSONDecoder().decode(ReceiptProbe.self, from: Data(contentsOf: retainedURL))
        guard let submittedTime = bound.submittedFixtureResults?["saved-submission"]?.completedAt else {
            fatalError("The matching submitted fixture result did not survive pruning.")
        }
        await retained.checkStatus(for: "saved-submission")
        guard let settled = retained.receipts.first(where: { $0.id == "saved-submission" }) else {
            fatalError("The submitted receipt disappeared.")
        }
        expect(settled.outcome == .completed && settled.reportedResultAt == submittedTime,
               "The surviving submitted job settles with the originally saved completion time.")
        let upgraded = CompanionStore(defaults: defaults, receiptArchiveURL: directory.appendingPathComponent("legacy-submitted.json"))
        let old = receipt(redeployOffer, from: upgraded)
        expect(old.outcome == .unknown && old.fixtureRetention == nil && !upgraded.canCheckStatus(old),
               "Legacy unresolved history stays quarantined and unmarked after relaunch.")
    }

    private static func sampleReceipt(
        _ id: String, offerID: String, outcome: ActionReceipt.Outcome,
        source: ActionReceipt.Source = .fixture, at date: Date,
        fixtureRetention: ActionReceipt.FixtureRetention? = nil
    ) -> ActionReceipt {
        let binding = ActionReceiptBinding(id: id, offerID: offerID, host: "server", planHash: "sample-\(id)")
        var receipt = ActionReceipt(
            binding: binding, title: id, subjectID: "unit-status", source: source, createdAt: date,
            fixtureRetention: fixtureRetention
        )
        if outcome == .unknown {
            receipt.markOutcomeUnknown()
        } else if outcome != .inFlight {
            if source == .fixture {
                expect(receipt.recordFixtureOutcome(outcome, at: date), "Constructs a fixture receipt at its source time.")
            } else {
                expect(receipt.recordVerifiedResult(VerifiedActionResult(binding: binding, outcome: outcome, reportedAt: date)),
                       "Constructs a host receipt at its source time.")
            }
        }
        return receipt
    }

    private static func reporterProof(_ id: String, at date: Date, observedAt: Date) -> ActionReceipt {
        var proof = sampleReceipt(id, offerID: reporterOffer, outcome: .completed, at: date, fixtureRetention: .recentHistory)
        expect(proof.recordObservation(ActionObservation(
            receiptID: id, host: proof.binding.host, subjectID: "unit-status", generation: id,
            observedAt: observedAt, state: .running
        ), source: .fixture), "Constructs a separate proof for the reporter.")
        return proof
    }

    private static func writeProbe(_ archive: ReceiptProbe, to url: URL) throws {
        try JSONEncoder().encode(archive).write(to: url, options: .atomic)
    }

    @MainActor
    private static func receipt(_ offerID: String, from store: CompanionStore) -> ActionReceipt {
        guard let receipt = store.receipts.first(where: { $0.offerID == offerID }) else {
            fatalError("Missing fixture receipt for \(offerID).")
        }
        return receipt
    }

    @MainActor
    private static func timer(_ store: CompanionStore) -> ReadingRow {
        guard let row = store.snapshot.units.first(where: { $0.id == "unit-status" }) else {
            fatalError("Missing reporter row.")
        }
        return row
    }

    @MainActor
    private static func pair(_ store: CompanionStore) {
        store.pairingDraft = CompanionSnapshot.pairingCode(fingerprint: CompanionSnapshot.fixtureHostFingerprint)
        expect(store.pairFixture() == nil && store.snapshot.connection == .fixture, "Valid fixture code pairs.")
    }

    private static func expect(_ condition: @autoclosure () -> Bool, _ message: String) {
        if !condition() { fatalError(message) }
    }
}
#else
/// A Release store has no fixture pairing and no simulated approval, so this phase drives
/// only what a shipped build can do: the labeled sample preview, the receipts it writes,
/// and the disconnected first run every launch starts from.
@main
struct CompanionStoreHarness {
    private static let reporterOffer = "unit/unit-status/restart"

    @MainActor
    static func main() throws {
        let arguments = CommandLine.arguments
        guard arguments.count == 4, let defaults = UserDefaults(suiteName: arguments[2]) else {
            fatalError("Run using the harness script.")
        }
        let archive = URL(fileURLWithPath: arguments[3])
        let store = CompanionStore(defaults: defaults, receiptArchiveURL: archive)
        switch arguments[1] {
        case "sample-preview": try samplePreview(store, defaults: defaults, archive: archive)
        default: fatalError("Unknown harness phase.")
        }
        print("CompanionStore \(arguments[1]): passed")
    }

    @MainActor
    private static func samplePreview(
        _ store: CompanionStore, defaults: UserDefaults, archive: URL
    ) throws {
        expect(store.snapshot.connection == .disconnected && !store.samplePreviewActive,
               "A Release store starts disconnected with the sample preview off.")
        expect(store.snapshot.allOffers.isEmpty && store.snapshot.units.isEmpty && store.receipts.isEmpty,
               "A disconnected Release store offers no control and holds no reading.")

        store.startSamplePreview()
        expect(store.samplePreviewActive && store.snapshot.connection == .fixture,
               "The sample preview switches the store to the labeled sample host.")
        for panel in PhoneDestination.allCases where panel != .overview && panel != .actionHistory {
            expect(!store.snapshot.rows(for: panel).isEmpty, "The sample preview fills the \(panel.rawValue) panel.")
        }
        expect(!store.snapshot.history.isEmpty && !store.snapshot.about.isEmpty
               && !store.snapshot.overviewOffers.isEmpty,
               "The sample preview also fills the history, the about rows and the overview controls.")
        expect(store.snapshot.banner.contains("Not the live fleet") && store.snapshot.mac.source == "Fixture host",
               "The sample host labels itself and never claims a live reading.")
        expect(store.snapshot.services.map(\.id) == CompanionSnapshot.fixture.services.map(\.id)
               && store.snapshot.units.map(\.id) == CompanionSnapshot.fixture.units.map(\.id),
               "The preview shows MusterKit's own fixture, so no second copy can drift.")

        guard let restart = store.snapshot.allOffers.first(where: { $0.id == reporterOffer }) else {
            fatalError("The sample preview is missing the reporting timer restart.")
        }
        store.begin(restart)
        guard let reviewed = store.plan, let session = store.beginAuthentication(for: reviewed) else {
            fatalError("The sample preview cannot review its own restart.")
        }
        store.finishAuthentication(for: reviewed, session: session, approved: true)
        guard let written = store.receipts.first else {
            fatalError("The sample preview wrote no receipt.")
        }
        expect(store.receipts.count == 1 && written.source == .fixture && written.offerID == reporterOffer,
               "A preview action writes a fixture receipt, never a host receipt.")

        store.stopSamplePreview()
        expect(!store.samplePreviewActive && store.snapshot.connection == .disconnected
               && store.snapshot.allOffers.isEmpty && store.snapshot.units.isEmpty,
               "Stopping the preview returns the store to the disconnected first run.")
        expect(store.receipts.allSatisfy { $0.source == .fixture },
               "A preview receipt stays a fixture receipt in the session that wrote it.")

        let persisted = try JSONDecoder().decode(ReceiptProbe.self, from: Data(contentsOf: archive))
        expect(persisted.receipts.count == 1 && persisted.receipts[0].source == .fixture,
               "The archive keeps the preview receipt as fixture evidence.")

        let relaunched = CompanionStore(defaults: defaults, receiptArchiveURL: archive)
        expect(relaunched.snapshot.connection == .disconnected && !relaunched.samplePreviewActive,
               "Every launch starts disconnected, because the preview persists nothing.")
        expect(relaunched.receipts.isEmpty && relaunched.receipts.allSatisfy { $0.source == .host },
               "No fixture receipt a preview wrote is loaded as a host receipt.")
        expect(relaunched.resultText == nil && relaunched.receiptStorageWarning == nil,
               "The preview leaves a readable archive for the next launch.")
    }

    private struct ReceiptProbe: Codable {
        let receipts: [ActionReceipt]
    }

    private static func expect(_ condition: @autoclosure () -> Bool, _ message: String) {
        if !condition() { fatalError(message) }
    }
}
#endif
