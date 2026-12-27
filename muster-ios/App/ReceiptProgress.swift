#if os(iOS) && canImport(ActivityKit)
import ActivityKit
import Foundation
import MusterKit
import WidgetKit

@MainActor
final class ReceiptProgress {
    static let shared = ReceiptProgress()

    private typealias ProgressActivity = Activity<ReceiptActivityAttributes>
    private static let mappingKey = "MusterIOS.fixtureActivityIdentifiers"
    private var activityIDs = UserDefaults.standard.dictionary(forKey: ReceiptProgress.mappingKey) as? [String: String] ?? [:]
    private var pendingUntil: [String: Date] = [:]
    private var needsUpdate = false
    private var reconciling = false

    func update(receipts: [ActionReceipt], snapshot: CompanionSnapshot) {
        var summary: FleetWidgetSummary? = snapshot.connection == .reported ? snapshot.serverWidgetSummary : nil
        #if DEBUG
        pendingUntil.removeAll()
        if snapshot.connection == .fixture {
            for receipt in receipts where receipt.source == .fixture && receipt.isPending {
                pendingUntil[receipt.id] = receipt.createdAt.addingTimeInterval(30 * 60)
            }
            let now = Date()
            if let current = FleetWidgetSummary.read(), current.status == .sample(pending: pendingUntil.count),
               current.isCurrent(at: now) {
                summary = current
            } else {
                summary = .sample(
                    pending: pendingUntil.count, at: now,
                    macWord: snapshot.mac.line, macState: FleetWidgetSummary.PlaceState(snapshot.mac.state),
                    serverWord: snapshot.server.line,
                    serverState: FleetWidgetSummary.PlaceState(snapshot.server.state),
                    openAttentionCount: snapshot.incidents(at: now).count
                )
            }
        }
        #endif
        if FleetWidgetSummary.publish(summary) {
            WidgetCenter.shared.reloadTimelines(ofKind: FleetWidgetSummary.kind)
        }

        needsUpdate = true
        guard !reconciling else { return }
        reconciling = true
        Task { await reconcile() }
    }

    private func reconcile() async {
        while needsUpdate {
            needsUpdate = false
            let activeReceiptIDs = Set(pendingUntil.keys)
            let current = activityIDs.filter { activeReceiptIDs.contains($0.key) }
            let retained = Set(current.values)
            for activity in ProgressActivity.activities where !retained.contains(activity.id) {
                await activity.end(nil, dismissalPolicy: .immediate)
            }

            // An update may have arrived while dismissing old activities.
            guard !needsUpdate else { continue }
            activityIDs = current

            #if DEBUG
            let now = Date()
            if ActivityAuthorizationInfo().areActivitiesEnabled {
                for (receiptID, staleDate) in pendingUntil where staleDate > now && activityIDs[receiptID] == nil {
                    let content = ActivityContent(state: ReceiptActivityAttributes.ContentState(), staleDate: staleDate)
                    if let activity = try? ProgressActivity.request(
                        attributes: ReceiptActivityAttributes(), content: content, pushType: nil
                    ) {
                        activityIDs[receiptID] = activity.id
                    }
                }
            }
            #endif
            UserDefaults.standard.set(activityIDs, forKey: Self.mappingKey)
        }
        reconciling = false
    }
}
#endif
