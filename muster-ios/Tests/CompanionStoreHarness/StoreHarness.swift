import Foundation
import MusterKit

/// Runs in separate processes so relaunch tests must recover from the actual receipt archive.
@main
struct CompanionStoreHarness {
    private static let reporterOffer = "unit/unit-status/restart"
    private static let updateOffer = "update/update-cli"
    private static let redeployOffer = "redeploy/unit-app"

    @MainActor
    static func main() throws {
        let arguments = CommandLine.arguments
        guard arguments.count == 4, let defaults = UserDefaults(suiteName: arguments[2]) else {
            fatalError("Run using the harness script.")
        }
        let archive = URL(fileURLWithPath: arguments[3])
        let store = CompanionStore(defaults: defaults, receiptArchiveURL: archive)
        switch arguments[1] {
        case "prepare":
            prepare(store)
            expect(FileManager.default.fileExists(atPath: arguments[3]), "The process wrote its receipt archive.")
        case "recover": recover(store)
        case "verify":
            verify(store)
        case "archive-prepare":
            try prepareArchiveFailures(defaults, in: archive.deletingLastPathComponent())
        case "archive-recover":
            recoverArchiveFailures(defaults, in: archive.deletingLastPathComponent())
            defaults.removePersistentDomain(forName: arguments[2])
        default: fatalError("Unknown harness phase.")
        }
        print("CompanionStore \(arguments[1]): passed")
    }

    @MainActor
    private static func prepare(_ store: CompanionStore) {
        expect(store.receipts.isEmpty, "Uses a fresh receipt archive.")
        store.disconnect()
        store.pairingDraft = "wrong code"
        expect(store.pairFixture() != nil && store.snapshot.connection == .disconnected, "Rejects a wrong fixture code.")
        pair(store)

        let restart = offer(reporterOffer, from: store)
        store.begin(restart)
        guard let reviewed = store.plan, let first = store.beginAuthentication(for: reviewed) else {
            fatalError("Cannot begin the first biometric session.")
        }
        store.cancelPlan()
        store.begin(offer(updateOffer, from: store))
        expect(store.plan == reviewed, "An authenticating plan cannot be replaced or cancelled.")
        store.finishAuthentication(for: reviewed, session: first, approved: false)
        store.cancelPlan()

        store.begin(restart)
        guard let nextPlan = store.plan, let second = store.beginAuthentication(for: nextPlan) else {
            fatalError("Cannot begin the second biometric session.")
        }
        store.finishAuthentication(for: reviewed, session: first, approved: true)
        expect(store.plan == nextPlan && store.isAuthenticating && store.receipts.isEmpty,
               "An old biometric callback cannot approve a new session, even for the same plan.")
        store.finishAuthentication(for: nextPlan, session: second, approved: false)
        store.cancelPlan()

        store.begin(restart)
        guard let backgroundPlan = store.plan, let backgroundSession = store.beginAuthentication(for: backgroundPlan) else {
            fatalError("Cannot begin the background interruption test.")
        }
        store.invalidateApprovalForBackground()
        store.finishAuthentication(for: backgroundPlan, session: backgroundSession, approved: true)
        expect(!store.isAuthenticating && store.plan == nil && store.receipts.isEmpty,
               "A late approval cannot execute after the app entered the background.")

        let oldReport = timer(store).observation
        let historyBefore = store.snapshot.history
        store.begin(restart)
        store.approve()
        let interrupted = receipt(reporterOffer, from: store)
        expect(interrupted.outcome == .unknown && interrupted.observation == nil, "Simulates a lost command result.")
        expect(store.openedReceiptID == interrupted.id, "The original receipt opens after interruption.")
        expect(timer(store).observation == oldReport, "The restart keeps the previous observation.")
        expect(timer(store).recovery == .waitingForReport, "The stale report stays visibly unresolved.")
        expect(store.snapshot.history == historyBefore, "Temporary fixture audit rows do not imply completion.")
        store.checkUnit(for: interrupted.id)
        expect(timer(store).observation == oldReport, "A fresh check is unavailable while the fixture result is unresolved.")

        store.begin(restart)
        expect(store.receipts.count == 1 && store.plan == nil && store.openedReceiptID == interrupted.id,
               "Repeated restart opens the existing receipt and cannot submit again.")

        store.begin(offer(updateOffer, from: store))
        store.approve()
        expect(receipt(updateOffer, from: store).outcome == .submitted, "Update is submitted without claiming completion.")

        store.begin(offer(redeployOffer, from: store))
        store.approve()
        expect(store.secondTapArmed && store.plan != nil && store.receipts.count == 2,
               "Redeploy requires a second confirmation.")
        store.approve()
        expect(receipt(redeployOffer, from: store).outcome == .submitted, "Redeploy is submitted after confirmation.")
    }

    @MainActor
    private static func recover(_ store: CompanionStore) {
        let interrupted = receipt(reporterOffer, from: store)
        let submittedUpdate = receipt(updateOffer, from: store)
        let submittedRedeploy = receipt(redeployOffer, from: store)
        let restoredGeneration = timer(store).observation?.generation
        expect(interrupted.outcome == .unknown && timer(store).recovery == .waitingForReport,
               "Relaunch restores the interrupted action and report context.")
        expect(submittedUpdate.outcome == .submitted && submittedRedeploy.outcome == .submitted,
               "Relaunch restores both submitted operations.")

        store.disconnect()
        expect(store.snapshot.connection == .disconnected && receipt(reporterOffer, from: store) == interrupted,
               "An action receipt is readable while disconnected.")
        store.checkStatus(for: interrupted.id)
        expect(receipt(reporterOffer, from: store) == interrupted, "Offline status cannot synthesize a result.")
        pair(store)
        let oldReport = timer(store).observation
        expect(oldReport?.generation == restoredGeneration && oldReport?.isCurrent(at: .now) == false,
               "Re-pairing still shows the stale fixture generation.")

        store.checkStatus(for: "unknown-request")
        expect(receipt(reporterOffer, from: store) == interrupted, "A mismatched request ID cannot settle the action.")
        store.checkStatus(for: interrupted.id)
        let completed = receipt(reporterOffer, from: store)
        expect(completed.id == interrupted.id && completed.outcome == .completed, "Same request ID receives the result.")
        expect(completed.observation == nil && timer(store).observation == oldReport,
               "Command completion does not make the old observation fresh.")
        expect(store.needsFollowUp(completed), "The resolved command remains actionable without fresh proof.")

        store.checkUnit(for: completed.id)
        let observed = receipt(reporterOffer, from: store)
        expect(observed.id == completed.id && observed.observation?.state == .running,
               "An independent unit read attaches to the original receipt.")
        expect(timer(store).recovery == nil && timer(store).observation?.generation != oldReport?.generation,
               "A fresh generation appears only after the independent read.")
        expect(timer(store).observation?.validFor == 45 * 60, "The new report retains the reporter validity window.")
        expect(!store.needsFollowUp(observed), "The repaired item leaves the follow-up queue.")

        for submitted in [submittedUpdate, submittedRedeploy] {
            store.checkStatus(for: submitted.id)
            let settled = receipt(submitted.offerID, from: store)
            expect(settled.id == submitted.id && settled.outcome == .completed && settled.observation == nil,
                   "A submitted action settles on its original ID without inventing target proof.")
        }

        store.begin(offer("unit/unit-status/logs", from: store))
        store.approve()
        expect(store.ephemeral?.contains("Fixture log") == true, "Sensitive log text is transiently visible.")
        expect(store.receipts.count == 4, "Status and evidence reads never launch duplicate operations.")
    }

    @MainActor
    private static func verify(_ store: CompanionStore) {
        let proved = receipt(reporterOffer, from: store)
        expect(proved.outcome == .completed && proved.observation?.generation == timer(store).observation?.generation,
               "A further relaunch preserves the receipt and exact observed generation.")
        expect(store.ephemeral == nil && store.resultText == nil, "Raw log text does not survive process relaunch.")
        expect(store.receipts.count == 4, "Only the original actions and log read have receipts.")
        expect(receipt(updateOffer, from: store).outcome == .completed && receipt(redeployOffer, from: store).outcome == .completed,
               "The two completed submitted actions remain in history.")
        verifyReportSession(store)
    }

    @MainActor
    private static func verifyReportSession(_ store: CompanionStore) {
        store.disconnect()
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
            try store.receiveVerifiedReport(session: session, metadata: metadata, payload: payload, now: time)
        } catch {
            fatalError("The paired report session refused its valid server projection.")
        }
        expect(store.snapshot.connection == .reported && store.snapshot.units.contains { $0.title == "sample.timer" },
               "The active report session displays its direct server projection.")
        store.disconnect()
        do {
            try store.receiveVerifiedReport(session: session, metadata: metadata, payload: payload, now: time)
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

    private struct ReceiptProbe: Decodable {
        let receipts: [ActionReceipt]
    }

    @MainActor
    private static func prepareArchiveFailures(_ defaults: UserDefaults, in directory: URL) throws {
        let malformed = Data("invalid fixture receipt file".utf8)
        let corruptURL = directory.appendingPathComponent("corrupt-receipts.json")
        try malformed.write(to: corruptURL, options: .atomic)
        let corrupt = CompanionStore(defaults: defaults, receiptArchiveURL: corruptURL)
        let original = corrupt.snapshot
        corrupt.begin(offer(bridgeRestart, from: corrupt))
        corrupt.approve()
        expect(corrupt.plan == nil && corrupt.receipts.isEmpty && corrupt.snapshot == original,
               "An invalid receipt archive prevents plan review and fixture changes.")
        expect(corrupt.resultText?.contains(corruptURL.lastPathComponent) == true
               && corrupt.resultText?.contains(directory.path) == false,
               "The diagnostic identifies only the archive's filename.")
        let preserved = try Data(contentsOf: corruptURL)
        expect(preserved == malformed, "The malformed archive is preserved.")

        let unreadableURL = directory.appendingPathComponent("unreadable-receipts.json")
        try FileManager.default.createDirectory(at: unreadableURL, withIntermediateDirectories: false)
        let unreadable = CompanionStore(defaults: defaults, receiptArchiveURL: unreadableURL)
        unreadable.begin(offer(bridgeRestart, from: unreadable))
        expect(unreadable.plan == nil && unreadable.resultText?.contains(unreadableURL.lastPathComponent) == true,
               "A nonmissing receipt read error locks action controls.")

        let unavailable = CompanionStore(defaults: defaults, receiptArchiveURL: nil)
        unavailable.begin(offer(bridgeRestart, from: unavailable))
        expect(unavailable.plan == nil && unavailable.resultText != nil, "A missing archive location locks actions.")

        let changedURL = directory.appendingPathComponent("changed-receipts.json")
        let changed = CompanionStore(defaults: defaults, receiptArchiveURL: changedURL)
        let beforeChange = changed.snapshot
        changed.begin(offer(bridgeRestart, from: changed))
        guard let reviewed = changed.plan, let token = changed.beginAuthentication(for: reviewed) else {
            fatalError("The initial archive permits plan review and exact-plan authentication.")
        }
        try malformed.write(to: changedURL, options: .atomic)
        changed.finishAuthentication(for: reviewed, session: token, approved: true)
        expect(changed.plan == nil && changed.receipts.isEmpty && changed.snapshot == beforeChange,
               "Execution rechecks the archive after authentication and preserves the fixture.")
        let unmodified = try Data(contentsOf: changedURL)
        expect(unmodified == malformed, "Execution preserves the changed file.")

        let initialFailureURL = directory.appendingPathComponent("initial-write-failure.json")
        let noWrite = CompanionStore(defaults: defaults, receiptArchiveURL: initialFailureURL) { _, _ in
            throw CocoaError(.fileWriteOutOfSpace)
        }
        let beforeFailedSave = noWrite.snapshot
        noWrite.begin(offer(bridgeRestart, from: noWrite))
        noWrite.approve()
        expect(noWrite.receipts.isEmpty && noWrite.snapshot == beforeFailedSave
               && noWrite.resultText?.contains("did not run") == true,
               "A failure to persist the original request prevents any fixture effect.")
        expect(!FileManager.default.fileExists(atPath: initialFailureURL.path), "No unsuccessful write is treated as durable.")

        let refusedURL = directory.appendingPathComponent("refused-receipts.json")
        let refused = CompanionStore(defaults: defaults, receiptArchiveURL: refusedURL)
        refused.begin(offer(bridgeRestart, from: refused))
        guard let plan = refused.plan, let index = refused.snapshot.services.firstIndex(where: { $0.id == "svc-bridge" }) else {
            fatalError("The mutating sample has a review and a service.")
        }
        refused.snapshot.services[index].detail = "State changed after review"
        let beforeRefusal = refused.snapshot
        refused.approve()
        let recordedRefusal = receipt(bridgeRestart, from: refused)
        expect(recordedRefusal.outcome == .refused && !recordedRefusal.isPending
               && recordedRefusal.binding.planHash == plan.planHash && refused.snapshot == beforeRefusal,
               "A refused mutation preserves its approved binding and has no effect.")

        let finalFailureURL = directory.appendingPathComponent("final-write-failure.json")
        var stagedID: String?
        let finalFailure = CompanionStore(defaults: defaults, receiptArchiveURL: finalFailureURL) { data, url in
            let candidate = try JSONDecoder().decode(ReceiptProbe.self, from: data).receipts
            guard let receipt = candidate.first, candidate.count == 1 else {
                fatalError("The original and final writes must use exactly one receipt.")
            }
            if let stagedID {
                expect(receipt.id == stagedID && receipt.outcome == .completed,
                       "The engine produced a terminal result on the original ID.")
                throw CocoaError(.fileWriteOutOfSpace)
            }
            expect(receipt.outcome == .unknown, "Before the effect the original outcome is durably unresolved.")
            stagedID = receipt.id
            try data.write(to: url, options: .atomic)
        }
        let beforeFinalLoss = finalFailure.snapshot
        finalFailure.begin(offer(bridgeRestart, from: finalFailure))
        finalFailure.approve()
        let unresolved = receipt(bridgeRestart, from: finalFailure)
        expect(unresolved.id == stagedID && unresolved.outcome == .unknown && finalFailure.snapshot == beforeFinalLoss,
               "A lost final write preserves the original unresolved ID and publishes no success.")
        expect(finalFailure.resultText?.contains("outcome remains unknown") == true,
               "A lost final write explains the uncertain result.")
        finalFailure.begin(offer(bridgeRestart, from: finalFailure))
        expect(finalFailure.plan == nil && finalFailure.openedReceiptID == unresolved.id,
               "A retry opens the unresolved receipt without sending a second command.")
    }

    @MainActor
    private static func recoverArchiveFailures(_ defaults: UserDefaults, in directory: URL) {
        let refusedURL = directory.appendingPathComponent("refused-receipts.json")
        let refused = CompanionStore(defaults: defaults, receiptArchiveURL: refusedURL)
        expect(receipt(bridgeRestart, from: refused).outcome == .refused, "A committed refusal stays refused after relaunch.")
        let lostURL = directory.appendingPathComponent("final-write-failure.json")
        let missingFinal = CompanionStore(defaults: defaults, receiptArchiveURL: lostURL)
        let unresolved = receipt(bridgeRestart, from: missingFinal)
        expect(unresolved.outcome == .unknown && unresolved.reportedResultAt == nil && unresolved.observation == nil,
               "Relaunch preserves only the original pending receipt when the final write was lost.")
        expect(!missingFinal.canCheckStatus(unresolved), "Recovery cannot invent a result for the pending receipt.")
        missingFinal.begin(offer(bridgeRestart, from: missingFinal))
        expect(missingFinal.plan == nil && missingFinal.openedReceiptID == unresolved.id && missingFinal.receipts.count == 1,
               "Relaunch quarantines the same action and cannot issue a retry.")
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
