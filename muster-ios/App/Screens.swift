import MusterKit
import SwiftUI
import UIKit

private enum Space: String, CaseIterable, Identifiable {
    case overview = "Overview", fleet = "Fleet", activity = "Activity", search = "Search"
    var id: Self { self }

    var symbol: String {
        switch self {
        case .overview: return "house"
        case .fleet: return "rectangle.3.group"
        case .activity: return "clock.arrow.circlepath"
        case .search: return "magnifyingglass"
        }
    }
}

enum PhoneRoute: Hashable {
    case panel(PhoneDestination)
    case record(ReadingKey)
    case receipt(String)
    case settings, pairing, about
    case checks(seat: String?, rule: String?, compare: Bool, drift: Bool)
}

private struct MasterAction: EnvironmentKey {
    static let defaultValue: ((PhoneRoute) -> Void)? = nil
}

private extension EnvironmentValues {
    var selectDetail: ((PhoneRoute) -> Void)? {
        get { self[MasterAction.self] }
        set { self[MasterAction.self] = newValue }
    }
}

struct RouteLink<Content: View>: View {
    @Environment(\.selectDetail) private var selectDetail
    let route: PhoneRoute
    @ViewBuilder let content: () -> Content

    var body: some View {
        if let selectDetail {
            Button { selectDetail(route) } label: {
                HStack {
                    content()
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.forward").font(.caption.bold())
                        .foregroundStyle(.secondary).accessibilityHidden(true)
                }
                .frame(minHeight: 44).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        } else {
            NavigationLink(value: route, label: content)
        }
    }
}

@MainActor
struct RootTabs: View {
    @Bindable var store: CompanionStore
    @Environment(ReadOnlyConnection.self) private var connection
    @Environment(\.horizontalSizeClass) private var width
    @Environment(\.dynamicTypeSize) private var textSize
    @Environment(\.scenePhase) private var scenePhase
    @State private var selected = Space.overview
    @State private var initialReading: ReadingKey?
    @State private var columns: NavigationSplitViewVisibility = .automatic
    @State private var paths: [Space: [PhoneRoute]] = [:]
    @State private var preferences: WorkspacePreferences
    @State private var evidenceSessions = EvidenceSessions()
    @State private var query = ""
    @State private var onboarding: OnboardingState
    @State private var showingOnboarding = false
    @State private var didRestore = false

    init(store: CompanionStore) {
        self.store = store
        _preferences = State(initialValue: WorkspacePreferences(defaults: store.defaults))
        _onboarding = State(initialValue: OnboardingState(store: UserDefaultsOnboardingFlags(defaults: store.defaults)))
    }

    var body: some View {
        Group {
            // The iPad's narrow list column truncates headings at the largest text sizes.
            // Both layouts use the same paths, so switching preserves the current task.
            if width == .regular && textSize < .accessibility3 {
                GeometryReader { frame in
                    split(narrow: frame.size.width < 950)
                }
            } else {
                TabView(selection: $selected) {
                    ForEach(Space.allCases) { space in
                        NavigationStack(path: path(space)) {
                            root(space).navigationDestination(for: PhoneRoute.self) { destination($0) }
                        }
                        .tabItem {
                            Label(space.rawValue, systemImage: space.symbol)
                                .accessibilityIdentifier("space.\(space.rawValue.lowercased())")
                        }
                        .badge(space == .activity ? followUps : 0)
                        .tag(space)
                    }
                }
            }
        }
        .environment(preferences)
        .environment(evidenceSessions)
        .background(shortcuts)
        .task(id: scenePhase) {
            guard scenePhase == .active else { return }
            if !didRestore {
                #if DEBUG
                await store.restoreCachedSnapshot()
                #else
                await connection.restore(store)
                #endif
                didRestore = true
            }
            #if !DEBUG
            while !Task.isCancelled {
                await connection.refresh(store)
                do { try await Task.sleep(for: .seconds(60)) } catch { return }
            }
            #endif
        }
        .sheet(item: Binding(get: { store.plan }, set: { if $0 == nil { store.cancelPlan() } })) { plan in
            PlanReviewSheet(plan: plan, store: store)
                .interactiveDismissDisabled(store.isAuthenticating)
                .privacySensitive()
        }
        .sheet(isPresented: Binding(
            get: { store.resultText != nil && store.plan == nil },
            set: { if !$0 { store.dismissResult() } }
        )) {
            ResultLogSheet(store: store)
        }
        .onChange(of: store.openedReceiptID) { _, id in
            guard let id else { return }
            paths[.activity] = [.receipt(id)]
            selected = .activity
            store.openedReceiptID = nil
        }
        .onChange(of: store.receipts, initial: true) { _, _ in updateProgress() }
        .onChange(of: store.snapshot.serverWidgetSummary) { _, _ in updateProgress() }
        .onChange(of: store.snapshot.connection, initial: true) { previous, current in
            initialReading = store.snapshot.incidents(at: Date()).first.map { ReadingKey($0.destination, $0.row.id) }
            guard previous != current else { return }
            updateProgress()
            paths = [:]
            query = ""
            preferences.clearSession()
            evidenceSessions.clear()
            selected = .overview
        }
        .onChange(of: scenePhase, initial: true) { _, phase in
            if phase != .active { store.dismissSensitiveResult() }
            if phase == .background { store.invalidateApprovalForBackground() }
            if phase == .active {
                if UIApplication.shared.isProtectedDataAvailable {
                    Task { await store.recoverInitialReceiptArchive() }
                }
                store.refreshReportAges(at: Date())
                updateProgress()
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.protectedDataDidBecomeAvailableNotification)) { _ in
            if scenePhase == .active { Task { await store.recoverInitialReceiptArchive() } }
        }
        .privacySensitive()
        // The explanation waits for the saved report to be restored, so a phone that
        // already holds one never sees it flash before its own readings appear.
        .onChange(of: didRestore, initial: true) { _, restored in
            guard restored else { return }
            showingOnboarding = onboarding.shows(connection: store.snapshot.connection)
        }
        .onChange(of: store.snapshot.connection) { _, connection in
            guard didRestore else { return }
            showingOnboarding = onboarding.shows(connection: connection)
        }
        .fullScreenCover(isPresented: $showingOnboarding) {
            OnboardingScreen(store: store, onDismiss: {
                onboarding.dismiss()
                showingOnboarding = false
            })
        }
        .safeAreaInset(edge: .bottom) {
            // The saved flag controls the next launch.  Observe the cover itself here
            // so closing it immediately restores Get Started, even if saving failed.
            if didRestore && !showingOnboarding && store.snapshot.connection == .disconnected {
                PairingReminderBar { showingOnboarding = true }
            } else if store.samplePreviewActive {
                Button { store.stopSamplePreview() } label: {
                    Label("End Sample Preview", systemImage: "stop.circle")
                        .font(.headline)
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .disabled(store.isAuthenticating || store.inFlight)
                .background(.regularMaterial)
                .accessibilityIdentifier("preview.end")
            }
        }
        .overlay {
            if scenePhase == .background {
                Color(uiColor: .systemBackground).ignoresSafeArea()
                    .overlay { Label("Muster", systemImage: "lock.shield").font(.title2) }
            }
        }
    }

    private func updateProgress() {
        // This enrollment authorizes health inside the unlocked app, not lock-screen publication.
        let snapshot: CompanionSnapshot = connection.enrolled && store.snapshot.connection == .reported
            ? .disconnected : store.snapshot
        ReceiptProgress.shared.update(receipts: store.receipts, snapshot: snapshot)
    }

    private var followUps: Int { store.receipts.filter { $0.isPending || store.needsFollowUp($0) }.count }

    private func path(_ space: Space) -> Binding<[PhoneRoute]> {
        Binding(get: { paths[space] ?? [] }, set: { paths[space] = $0 })
    }

    private func detailPath(_ space: Space, root: PhoneRoute) -> Binding<[PhoneRoute]> {
        Binding(get: { Array((paths[space] ?? []).dropFirst()) }, set: { next in
            guard (paths[space]?.first ?? suggestedDetail(space)) == root else { return }
            if paths[space]?.first == nil && next.isEmpty { return }
            paths[space] = [root] + next
        })
    }

    private func suggestedDetail(_ space: Space) -> PhoneRoute? {
        switch space {
        case .overview:
            if let initialReading, store.snapshot.reading(initialReading) != nil { return .record(initialReading) }
            if store.snapshot.connection == .disconnected { return .settings }
            return store.snapshot.incidents(at: Date()).first.map { .record(ReadingKey($0.destination, $0.row.id)) }
        case .fleet: return .panel(.seats)
        case .activity: return store.receipts.first.map { .receipt($0.id) }
        case .search: return nil
        }
    }

    private func split(narrow: Bool) -> some View {
        NavigationSplitView(columnVisibility: $columns) {
            List {
                ForEach(Space.allCases) { space in
                    Button {
                        selected = space
                        if narrow { columns = .doubleColumn }
                    } label: {
                        Label(space.rawValue, systemImage: space.symbol)
                            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(space.rawValue)
                    .accessibilityIdentifier("space.\(space.rawValue.lowercased())")
                    .accessibilityAddTraits(selected == space ? .isSelected : [])
                    .badge(space == .activity ? followUps : 0)
                    .listRowBackground(selected == space ? Color.accentColor.opacity(0.14) : Color.clear)
                }
            }
            .listStyle(.sidebar)
            .navigationTitle("Muster")
            .navigationSplitViewColumnWidth(min: 155, ideal: 190, max: 260)
        } content: {
            let space = selected
            root(space)
                .environment(\.selectDetail, { paths[space] = [$0] })
                .id(space)
                .navigationSplitViewColumnWidth(min: 265, ideal: 350, max: 500)
        } detail: {
            if let first = paths[selected]?.first ?? suggestedDetail(selected) {
                NavigationStack(path: detailPath(selected, root: first)) {
                    destination(first)
                        .navigationDestination(for: PhoneRoute.self) { destination($0) }
                }
                .id(first)
            } else {
                ContentUnavailableView("Select an Item", systemImage: selected.symbol,
                    description: Text("Choose a reading, panel or receipt to see its details here."))
            }
        }
        .navigationSplitViewStyle(.balanced)
        .onChange(of: narrow, initial: true) { _, isNarrow in
            columns = isNarrow ? .doubleColumn : .all
        }
    }

    @ViewBuilder private func root(_ space: Space) -> some View {
        switch space {
        case .overview: OverviewScreen(store: store)
        case .fleet: FleetScreen(store: store)
        case .activity: ActivityScreen(store: store)
        case .search: SearchScreen(store: store, query: $query)
        }
    }

    @ViewBuilder private func destination(_ route: PhoneRoute) -> some View {
        switch route {
        case .panel(.overview): OverviewScreen(store: store)
        case .panel(.actionHistory): ActivityScreen(store: store)
        case .panel(let panel): PanelScreen(store: store, destination: panel)
        case .record(let key): ReadingScreen(store: store, key: key)
        case .receipt(let id): ReceiptScreen(store: store, id: id)
        case .settings: SettingsScreen(store: store)
        case .about: AboutScreen(store: store)
        case .pairing:
            #if DEBUG
            PairingScreen(store: store)
            #else
            PairingScanScreen(store: store)
            #endif
        case let .checks(seat, rule, compare, drift):
            SeatEvidenceScreen(store: store, initialSeatID: seat, startsInComparison: compare,
                               initialRuleID: rule, startsWithDrift: drift)
        }
    }

    private var shortcuts: some View {
        Group {
            Button("Overview") { selected = .overview }.keyboardShortcut("1")
            Button("Fleet") { selected = .fleet }.keyboardShortcut("2")
            Button("Activity") { selected = .activity }.keyboardShortcut("3")
            Button("Search") { selected = .search; paths[.search] = [] }.keyboardShortcut("k")
        }
        .hidden().accessibilityHidden(true)
    }
}
