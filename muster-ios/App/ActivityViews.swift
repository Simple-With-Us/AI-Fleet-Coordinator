import LocalAuthentication
import MusterKit
import SwiftUI

extension CompanionStore {
    func unitCheckLabel(_ receipt: ActionReceipt) -> String {
        if receiptStorageWarning != nil { return "Check Unavailable" }
        return canCheckUnit(receipt) ? "Check Unit" : "Reconnect to Check Unit"
    }
}

@MainActor
struct ReceiptStorageNotice: View {
    let store: CompanionStore

    var body: some View {
        if let warning = store.receiptStorageWarning {
            Label(warning, systemImage: "lock.trianglebadge.exclamationmark")
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

@MainActor
struct ActivityScreen: View {
    @Bindable var store: CompanionStore
    @State private var query = ""
    @State private var filter = ActivityFilter.all
    /// The last grouping this screen built, so a body pass that changes nothing about
    /// the receipts, the filter or the query does not rebuild it.
    @State private var derivation = DerivationMemo<ActivityKey, ActivityDerivation>()

    private enum ActivityFilter: String, CaseIterable {
        case all = "All", actions = "Actions", drift = "Drift"

        var includesActions: Bool { self == .all || self == .actions }
        var includesDrift: Bool { self == .all || self == .drift }
    }

    private struct ReceiptSections {
        var auditIDs: Set<String> = []
        var observedRunning: Set<String> = []
        var pending: [ActionReceipt] = []
        var history: [ActionReceipt] = []
    }

    private struct ActivityKey: Equatable {
        let archiveRevision: Int
        let snapshotRevision: Int
        let filter: ActivityFilter
        let query: String
    }

    private struct ActivityDerivation {
        var sections = ReceiptSections()
        var audits = [AuditRow]()
        var drift = [ReadingRow]()
    }

    private func receiptSections(_ sections: inout ReceiptSections) {
        for receipt in store.receipts {
            if receipt.observation?.state == .running { sections.observedRunning.insert(receipt.id) }
            guard filter.includesActions else { continue }
            // Index every receipt before search so a hidden match never reappears as an audit row.
            sections.auditIDs.insert("audit-" + receipt.id)
            guard receipt.matches(query) || receipt.id.localizedCaseInsensitiveContains(query) else { continue }
            if receipt.isPending || store.needsFollowUp(receipt) {
                sections.pending.append(receipt)
            } else {
                sections.history.append(receipt)
            }
        }
    }

    private func derive() -> ActivityDerivation {
        let key = ActivityKey(
            archiveRevision: store.archiveRevision, snapshotRevision: store.snapshotRevision,
            filter: filter, query: query
        )
        return derivation.value(for: key) {
            var made = ActivityDerivation()
            receiptSections(&made.sections)
            made.audits = store.snapshot.history.filter { row in
                filter.includesActions && !made.sections.auditIDs.contains(row.id) &&
                    (query.isEmpty || [row.title, row.detail].joined(separator: " ").localizedCaseInsensitiveContains(query))
            }
            made.drift = store.snapshot.drift.filter { row in
                filter.includesDrift &&
                    (query.isEmpty || [row.title, row.detail].joined(separator: " ").localizedCaseInsensitiveContains(query))
            }
            return made
        }
    }

    var body: some View {
        let derived = derive()
        let sections = derived.sections
        let audits = derived.audits
        let drift = derived.drift
        let pending = sections.pending
        let history = sections.history

        List {
            ReceiptStorageNotice(store: store)
            RefreshNotice(store: store)
            Picker("Show Activity", selection: $filter) {
                ForEach(ActivityFilter.allCases, id: \.self) { Text($0.rawValue).tag($0) }
            }
            .pickerStyle(.segmented)
            if pending.isEmpty && history.isEmpty && audits.isEmpty && drift.isEmpty && store.receiptStorageWarning == nil {
                if query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    ContentUnavailableView(
                        "No Activity", systemImage: "list.bullet.clipboard",
                        description: Text(filter == .drift ? "No drift has been reported." : "Operations you approve appear here.")
                    )
                } else {
                    ContentUnavailableView.search(text: query)
                }
            }
            if !pending.isEmpty {
                Section {
                    ForEach(pending) { receipt in receiptLink(receipt) }
                } header: {
                    MusterSectionHeader("Open Actions")
                }
            }
            if !history.isEmpty {
                Section {
                    ForEach(history) { receipt in receiptLink(receipt) }
                } header: {
                    MusterSectionHeader("Action History")
                }
            }
            if !drift.isEmpty {
                Section {
                    ForEach(drift) { row in
                        TimelineView(.periodic(from: .now, by: 30)) { tick in
                            ReadingLink(key: ReadingKey(.driftHistory, row.id), row: row, now: tick.date)
                        }
                    }
                } header: {
                    MusterSectionHeader("Drift")
                }
            }
            if !audits.isEmpty {
                Section {
                    ForEach(audits) { row in
                        ReadingLine(title: row.title, detail: row.detail, state: row.state, source: row.when)
                    }
                } header: {
                    MusterSectionHeader("Reported Actions")
                }
            }
        }
        .navigationTitle("Activity")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await store.refreshNow(.cheap) }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                RefreshButton(store: store, kind: .cheap)
            }
        }
        .sensoryFeedback(.success, trigger: sections.observedRunning) { before, after in
            !after.isSubset(of: before)
        }
        .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always),
                    prompt: "Search Activity")
    }

    private func receiptLink(_ receipt: ActionReceipt) -> some View {
        RouteLink(route: .receipt(receipt.id)) {
            MusterRow(
                title: receipt.title,
                metadata: receipt.source.title + " · " + ReceiptClock.string(receipt.createdAt)
            ) {
                StatusPill(style: MusterStatusStyle(receipt.outcome))
            } extra: {
                if store.needsFollowUp(receipt) {
                    Label(store.unitCheckLabel(receipt), systemImage: "eye")
                        .font(.subheadline)
                }
            }
        }
    }
}

@MainActor
struct ReceiptScreen: View {
    @Bindable var store: CompanionStore
    let id: String
    @AccessibilityFocusState private var focus: Focus?

    private enum Focus: Hashable {
        case outcome
        case observation
    }

    var body: some View {
        Group {
            if let receipt = store.receipts.first(where: { $0.id == id }) {
                receiptBody(receipt)
                    .onChange(of: receipt.outcome) { _, _ in focus = .outcome }
                    .onChange(of: receipt.observation) { _, _ in focus = .observation }
            } else {
                ContentUnavailableView(
                    "Receipt Unavailable", systemImage: "list.bullet.clipboard",
                    description: Text("This action receipt is no longer available on this device.")
                )
            }
        }
        .navigationTitle("Action Receipt")
        .navigationBarTitleDisplayMode(.inline)
    }

    private func receiptBody(_ receipt: ActionReceipt) -> some View {
        List {
            ReceiptStorageNotice(store: store)
            Section {
                Text(receipt.title)
                    .font(.title2.bold())
                    .accessibilityAddTraits(.isHeader)
                Text(hostTitle(receipt.binding.host))
                if receipt.source == .fixture {
                    Label("Sample Action", systemImage: "info.circle")
                        .foregroundStyle(MusterColor.metadata)
                }
            }
            Section {
                ReceiptOutcomeLabel(receipt: receipt)
                    .accessibilityFocused($focus, equals: .outcome)
                if let time = receipt.reportedResultAt {
                    let acknowledgement = receipt.outcome == .submitted ||
                        (receipt.source == .fixture && receipt.outcome == .unknown)
                    Text((acknowledgement ? "Accepted " : "Reported ") + ReceiptClock.string(time))
                        .font(.subheadline.monospacedDigit())
                        .foregroundStyle(MusterColor.metadata)
                }
                if receipt.outcome == .unknown && (receipt.source == .fixture || receipt.reportedResultAt == nil) {
                    Text("Muster has no confirmed final result.  Check the original request before trying again.")
                        .foregroundStyle(MusterColor.metadata)
                }
                if receipt.outcome == .submitted {
                    Text(receipt.source == .fixture ? "The sample host accepted the request.  Its final result is still pending." : "The request was accepted.  Its final result is still pending.")
                        .foregroundStyle(MusterColor.metadata)
                }
                if receipt.isPending && !store.canCheckStatus(receipt) && store.receiptStorageWarning == nil {
                    if store.snapshot.connection == .disconnected {
                        Text("Reconnect to check this request.").foregroundStyle(MusterColor.metadata)
                    } else {
                        Text("No status lookup is available.  Keep the request ID for review on the host.")
                            .foregroundStyle(MusterColor.metadata)
                    }
                }
                if store.canCheckStatus(receipt) {
                    Button("Check Status") { Task { await store.checkStatus(for: id) } }
                        .frame(minHeight: 44)
                        .accessibilityHint("Checks the original action without running it again.")
                }
            } header: {
                MusterSectionHeader("Command Outcome")
            }
            Section {
                if let observation = receipt.observation {
                    VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                        Label(observation.state.title, systemImage: "eye")
                        Text("Observed " + ReceiptClock.string(observation.observedAt)).monospacedDigit()
                        Text("Report generation " + observation.generation).monospacedDigit()
                    }
                    .accessibilityElement(children: .combine)
                    .accessibilityFocused($focus, equals: .observation)
                } else {
                    Text("No follow-up observation has been recorded.")
                        .foregroundStyle(MusterColor.metadata)
                }
                if store.needsFollowUp(receipt) && !store.canCheckUnit(receipt) && store.receiptStorageWarning == nil {
                    Text("Reconnect to check this unit.").foregroundStyle(MusterColor.metadata)
                }
                if store.canCheckUnit(receipt) {
                    Button("Check Unit") { Task { await store.checkUnit(for: id) } }
                        .frame(minHeight: 44)
                        .accessibilityHint("Reads a new sample report for this unit.")
                }
            } header: {
                MusterSectionHeader("Follow-Up Observation")
            }
            Section {
                DisclosureGroup("Request Details") {
                    LabeledContent("Requested", value: ReceiptClock.string(receipt.createdAt))
                        .monospacedDigit()
                    receiptIdentifier("Request ID", value: receipt.id)
                    receiptIdentifier("Target", value: receipt.target ?? receipt.subjectID)
                    if let scope = receipt.scope {
                        receiptIdentifier("Scope", value: scope)
                    }
                    receiptIdentifier("Plan Hash", value: receipt.binding.planHash)
                }
                .frame(minHeight: 44)
            } header: {
                MusterSectionHeader("Details")
            }
        }
    }

    private func receiptIdentifier(_ title: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
            Text(title)
            Text(value)
                .font(.callout.monospaced())
                .textSelection(.enabled)
        }
        .accessibilityElement(children: .combine)
    }
}

@MainActor
struct PlanReviewSheet: View {
    let plan: ActionPlan
    @Bindable var store: CompanionStore
    @State private var biometricError: String?
    @AccessibilityFocusState private var errorFocused: Bool

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text(plan.title)
                        .font(.title2.bold())
                        .accessibilityAddTraits(.isHeader)
                    LabeledContent("Host", value: hostTitle(plan.host))
                    VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                        Text("Target")
                        Text(plan.target)
                            .font(.callout.monospaced())
                            .textSelection(.enabled)
                    }
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("Target")
                    .accessibilityValue(plan.target)
                    .accessibilityIdentifier("plan.target.value")
                    if let scope = plan.scope {
                        LabeledContent("Scope", value: scope)
                            .accessibilityElement(children: .ignore)
                            .accessibilityLabel("Scope")
                            .accessibilityValue(scope)
                            .accessibilityIdentifier("plan.scope.value")
                            .textSelection(.enabled)
                    }
                    if let weight = plan.cpuWeight {
                        LabeledContent("Current", value: plan.currentValue ?? "Unknown")
                            .textSelection(.enabled)
                        LabeledContent("Proposed", value: weight.formatted())
                            .monospacedDigit()
                        LabeledContent("Applies To", value: plan.appliesTo ?? "Unknown")
                            .textSelection(.enabled)
                    }
                    Text(plan.risk)
                } header: {
                    MusterSectionHeader("Action")
                }
                Section {
                    DisclosureGroup("Plan Details") {
                        ForEach(plan.steps.indices, id: \.self) { index in
                            Text(plan.steps[index])
                        }
                        Text(plan.planHash)
                            .font(.callout.monospaced())
                            .textSelection(.enabled)
                    }
                    .frame(minHeight: 44)
                } header: {
                    MusterSectionHeader("Plan")
                }
                if plan.needsSecondTap && store.secondTapArmed {
                    Section {
                        Label("Confirm the action and its impact before approving.", systemImage: "exclamationmark.triangle")
                    }
                }
                if let biometricError {
                    Section {
                        Label(biometricError, systemImage: "exclamationmark.circle")
                            .accessibilityFocused($errorFocused)
                    }
                }
                Section {
                    Button(approveTitle) { approveWithBiometrics() }
                        .buttonStyle(MusterPrimaryButtonStyle(isEnabled: !store.isAuthenticating))
                        .disabled(store.isAuthenticating)

                    Button("Cancel", role: .cancel) { store.cancelPlan() }
                        .buttonStyle(MusterSecondaryButtonStyle(isEnabled: !store.isAuthenticating))
                        .keyboardShortcut(.cancelAction)
                        .disabled(store.isAuthenticating)

                    #if DEBUG
                    if store.snapshot.connection == .fixture {
                        Button(simulateTitle) { Task { await store.approve() } }
                            .buttonStyle(.plain)
                            .font(.subheadline)
                            .foregroundStyle(MusterColor.metadata)
                            .frame(maxWidth: .infinity, minHeight: 44)
                            .disabled(store.isAuthenticating)
                    }
                    #endif
                }
            }
            .navigationTitle("Plan Review")
            .navigationBarTitleDisplayMode(.inline)
        }
        .interactiveDismissDisabled(store.isAuthenticating)
        .onChange(of: biometricError) { _, message in errorFocused = message != nil }
    }

    private var needsConfirmation: Bool { plan.needsSecondTap && !store.secondTapArmed }

    private var approveTitle: String {
        if store.isAuthenticating { return "Awaiting Biometric Approval" }
        return needsConfirmation ? "Continue To Confirmation" : "Approve With Biometrics"
    }

    private var simulateTitle: String {
        needsConfirmation ? "Review Sample Confirmation" : "Simulate Approval"
    }

    private func approveWithBiometrics() {
        if needsConfirmation {
            store.armSecondTap()
            return
        }
        let context = LAContext()
        guard context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil) else {
            biometricError = "Biometric approval is unavailable on this device."
            return
        }
        guard let session = store.beginAuthentication(for: plan) else { return }
        biometricError = nil
        context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: plan.title) { approved, _ in
            Task { @MainActor in
                await store.finishAuthentication(for: plan, session: session, approved: approved)
                if !approved {
                    biometricError = "Biometric approval was not completed."
                }
            }
        }
    }
}

@MainActor
private struct ReceiptOutcomeLabel: View {
    let receipt: ActionReceipt

    var body: some View {
        StatusPill(style: MusterStatusStyle(receipt.outcome))
    }
}

private func hostTitle(_ host: String) -> String {
    switch host {
    case "mac": return "The Mac"
    case "server": return "The Server"
    default: return host
    }
}

private enum ReceiptClock {
    static func string(_ date: Date) -> String {
        formatter.string(from: date)
    }

    private static let formatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(identifier: "America/Chicago")
        formatter.dateFormat = "MMM d, yyyy 'at' h:mm a"
        return formatter
    }()
}
