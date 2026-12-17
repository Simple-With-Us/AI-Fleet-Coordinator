import CoreImage.CIFilterBuiltins
import LocalAuthentication
import MusterKit
import SwiftUI
import UIKit

struct RootTabs: View {
    @Bindable var store: CompanionStore

    var body: some View {
        TabView {
            tab(.overview) { OverviewScreen(store: store) }
            tab(.mac) { PlaceScreen(store: store, tab: .mac) }
            tab(.server) { PlaceScreen(store: store, tab: .server) }
            tab(.fleet) { PlaceScreen(store: store, tab: .fleet) }
            tab(.actions) { ActionsScreen(store: store) }
        }
        .tabViewStyle(.sidebarAdaptable)
        .sheet(item: planBinding) { plan in
            PlanReviewSheet(plan: plan, store: store)
        }
        .alert("Result", isPresented: resultBinding) {
            Button("OK", role: .cancel) { store.dismissResult() }
        } message: {
            Text(resultMessage)
        }
    }

    private var planBinding: Binding<ActionPlan?> {
        Binding(get: { store.plan }, set: { store.plan = $0 })
    }

    private var resultBinding: Binding<Bool> {
        Binding(
            get: { store.resultText != nil && store.plan == nil },
            set: { if !$0 { store.dismissResult() } }
        )
    }

    private var resultMessage: String {
        var lines = [store.resultText ?? ""]
        if let ephemeral = store.ephemeral, !ephemeral.isEmpty {
            lines.append(ephemeral)
        }
        return lines.joined(separator: "\n")
    }

    private func tab<Content: View>(_ tab: PhoneTab, @ViewBuilder content: () -> Content) -> some View {
        NavigationStack { content() }
            .tabItem { Label(tab.title, systemImage: tab.systemImage) }
    }
}

extension ActionPlan: Identifiable {
    public var id: String { offerID + planHash }
}

struct OverviewScreen: View {
    @Bindable var store: CompanionStore

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                BannerCard(text: store.snapshot.banner)
                attentionGroup
                CardGroup(title: "Health") {
                    placeRow("The Mac", card: store.snapshot.mac)
                    Divider()
                    placeRow("The Server", card: store.snapshot.server)
                }
                CardGroup(title: "Verdict") {
                    Text(store.snapshot.verdict)
                        .padding(.vertical, 10)
                        .frame(minHeight: 44, alignment: .leading)
                    Text(store.snapshot.refreshedNote)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .padding(.bottom, 10)
                }
                if let title = store.snapshot.inFlightTitle {
                    BannerCard(text: "In flight: \(title)")
                }
                offers(store.snapshot.overviewOffers)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .frame(maxWidth: 720)
            .frame(maxWidth: .infinity)
        }
        .background(Color(uiColor: .systemGroupedBackground))
        .navigationTitle("Muster")
        .navigationBarTitleDisplayMode(.inline)
        .navigationDestination(for: PhoneRoute.self) { route in
            switch route {
            case .settings:
                SettingsScreen(store: store)
            case .pairing:
                #if DEBUG
                PairingScreen(store: store)
                #else
                Text("The live bridge is not enabled in this build.")
                #endif
            case .about:
                AboutScreen(store: store)
            }
        }
        .toolbar {
            NavigationLink(value: PhoneRoute.settings) {
                Image(systemName: "gearshape")
                    .accessibilityLabel("Settings")
            }
        }
    }

    private func placeRow(_ title: String, card: PlaceCard) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(title)
                Spacer()
                StatusLabel(state: card.state)
            }
            Text(card.line).font(.subheadline).foregroundStyle(.secondary)
            Text(card.source).font(.caption).foregroundStyle(.tertiary)
        }
        .padding(.vertical, 10)
        .frame(minHeight: 44, alignment: .leading)
    }

    @ViewBuilder
    private var attentionGroup: some View {
        let items = store.snapshot.attentionItems
        if !items.isEmpty {
            CardGroup(title: "Needs Attention") {
                ForEach(items) { item in
                    VStack(alignment: .leading, spacing: 0) {
                        Text(item.destination.title)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        ReadingLine(
                            title: item.row.title, detail: item.row.detail,
                            state: item.row.state, source: item.row.source
                        )
                    }
                    if item.id != items.last?.id {
                        Divider()
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func offers(_ rows: [ControlOffer]) -> some View {
        if !rows.isEmpty {
            CardGroup(title: "Checks") {
                ForEach(rows) { offer in
                    OfferButton(offer: offer) { store.begin(offer) }
                }
            }
        }
    }
}

struct PlaceScreen: View {
    @Bindable var store: CompanionStore
    let tab: PhoneTab

    var body: some View {
        List {
            Section {
                BannerCard(text: store.snapshot.banner)
                    .listRowInsets(EdgeInsets())
                    .listRowBackground(Color.clear)
            }
            ForEach(PhoneDestination.listed(in: tab)) { destination in
                NavigationLink(value: destination) {
                    HStack {
                        Label(destination.title, systemImage: destination.systemImage)
                        Spacer()
                        if let worst = store.snapshot.worstState(for: destination), worst != .healthy {
                            StatusLabel(state: worst)
                        }
                    }
                }
            }
            if tab == .mac {
                NavigationLink(value: PhoneRoute.about) {
                    Label("About This Mac", systemImage: "info.circle")
                }
            }
        }
        .navigationTitle(tab.title)
        .navigationBarTitleDisplayMode(.inline)
        .navigationDestination(for: PhoneDestination.self) { destination in
            PanelScreen(store: store, destination: destination)
        }
        .navigationDestination(for: PhoneRoute.self) { route in
            switch route {
            case .about:
                AboutScreen(store: store)
            case .settings:
                SettingsScreen(store: store)
            case .pairing:
                EmptyView()
            }
        }
    }
}

enum PhoneRoute: Hashable {
    case about
    case settings
    case pairing
}

struct PanelScreen: View {
    @Bindable var store: CompanionStore
    let destination: PhoneDestination

    var body: some View {
        let rows = store.snapshot.rows(for: destination)
        List {
            Section {
                Text(destination.sourceLine)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }
            if rows.isEmpty {
                Section {
                    ContentUnavailableView(
                        store.snapshot.connection == .disconnected ? "No Readings" : "No Rows",
                        systemImage: store.snapshot.connection == .disconnected ? "wifi.slash" : "tray",
                        description: Text(
                            store.snapshot.connection == .disconnected
                                ? "No paired host has reported this panel yet."
                                : "This panel has no rows in the current report."
                        )
                    )
                }
            } else {
                ForEach(rows) { row in
                    Section {
                        ReadingLine(title: row.title, detail: row.detail, state: row.state, source: row.source)
                        ForEach(row.controls) { offer in
                            OfferButton(offer: offer) { store.begin(offer) }
                        }
                    }
                }
            }
        }
        .navigationTitle(destination.title)
        .navigationBarTitleDisplayMode(.inline)
    }
}

struct ActionsScreen: View {
    @Bindable var store: CompanionStore

    var body: some View {
        List {
            Section("In Flight") {
                Text(store.snapshot.inFlightTitle ?? "Nothing in flight")
                    .foregroundStyle(store.snapshot.inFlightTitle == nil ? .secondary : .primary)
            }
            Section("Can Run On The Fixture") {
                let runnable = store.snapshot.allOffers.filter(\.canRun)
                if runnable.isEmpty {
                    Text("No paired bridge.\u{00A0} Nothing can run.")
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(runnable) { offer in
                        OfferButton(offer: offer) { store.begin(offer) }
                    }
                }
            }
            Section("Stays Off The Phone") {
                let held = store.snapshot.allOffers.filter { !$0.canRun }
                if held.isEmpty {
                    Text("None in this report")
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(held) { offer in
                        OfferButton(offer: offer) { store.begin(offer) }
                    }
                }
            }
            Section("Action History") {
                if store.snapshot.history.isEmpty {
                    Text("No actions")
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(store.snapshot.history) { row in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(row.title)
                            Text(row.detail).font(.subheadline).foregroundStyle(.secondary)
                            Text(row.when).font(.caption).foregroundStyle(.tertiary)
                        }
                        .padding(.vertical, 6)
                    }
                }
            }
        }
        .navigationTitle("Actions")
        .navigationBarTitleDisplayMode(.inline)
    }
}

struct PlanReviewSheet: View {
    let plan: ActionPlan
    @Bindable var store: CompanionStore

    var body: some View {
        NavigationStack {
            List {
                Section("Plan") {
                    Text(plan.title).font(.headline)
                    Text(plan.place).font(.subheadline).foregroundStyle(.secondary)
                    Text(plan.risk)
                    ForEach(plan.steps, id: \.self) { step in
                        Text(step)
                    }
                    Text("Plan hash \(plan.planHash)")
                        .font(.caption.monospaced())
                        .textSelection(.enabled)
                }
                if plan.needsSecondTap && store.secondTapArmed {
                    Section {
                        Text("This is the second tap.\u{00A0} Approving now runs the fixture plan.")
                    }
                }
                Section {
                    Button(approveTitle) { approve() }
                        .frame(minHeight: 44)
                    Button("Cancel", role: .cancel) { store.cancelPlan() }
                        .frame(minHeight: 44)
                    #if DEBUG
                    Button("Approve Fixture Without Face ID") { store.approve() }
                        .frame(minHeight: 44)
                    #endif
                }
            }
            .navigationTitle("Plan Review")
            .navigationBarTitleDisplayMode(.inline)
        }
        .presentationDetents([.medium, .large])
    }

    private var approveTitle: String {
        if plan.needsSecondTap && !store.secondTapArmed {
            return plan.offerID.hasPrefix("redeploy/") ? "Redeploy Needs A Second Tap" : "Stop Needs A Second Tap"
        }
        return "Approve With Face ID"
    }

    private func approve() {
        if plan.needsSecondTap && !store.secondTapArmed {
            store.armSecondTap()
            return
        }
        let context = LAContext()
        var error: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &error) else {
            store.resultText = "Face ID is not available.\u{00A0} Nothing ran."
            store.cancelPlan()
            return
        }
        context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: plan.title) { ok, _ in
            Task { @MainActor in
                if ok {
                    store.approve()
                } else {
                    store.resultText = "Face ID was not approved.\u{00A0} Nothing ran."
                    store.cancelPlan()
                }
            }
        }
    }
}

struct SettingsScreen: View {
    @Bindable var store: CompanionStore

    var body: some View {
        List {
            Section("Theme") {
                ForEach(CompanionStore.ThemeChoice.allCases) { choice in
                    Button {
                        store.setTheme(choice)
                    } label: {
                        HStack {
                            Text(choice.title)
                            Spacer()
                            if store.theme == choice {
                                Image(systemName: "checkmark")
                            }
                        }
                    }
                    .frame(minHeight: 44)
                }
            }
            Section("This Phone") {
                LabeledContent("Bridge", value: store.snapshot.connection == .disconnected ? "Off" : "Fixture")
                #if DEBUG
                NavigationLink("Pair With Fixture", value: PhoneRoute.pairing)
                #else
                Text("The live bridge is not enabled in this build.")
                    .foregroundStyle(.secondary)
                #endif
                if store.snapshot.connection != .disconnected {
                    Button("Disconnect", role: .destructive) { store.disconnect() }
                        .frame(minHeight: 44)
                }
            }
            Section("This Build") {
                Text("Muster for iPhone and iPad")
                Text("Live machine control is not in this build.")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }
        }
        .navigationTitle("Settings")
        .navigationBarTitleDisplayMode(.inline)
    }
}

struct AboutScreen: View {
    @Bindable var store: CompanionStore

    var body: some View {
        List {
            ForEach(store.snapshot.about) { row in
                ReadingLine(title: row.title, detail: row.detail, state: row.state, source: row.source)
            }
            if store.snapshot.about.isEmpty {
                Text("No paired host")
                    .foregroundStyle(.secondary)
            }
            Section("Kept On The Mac") {
                Text("Folders, Keep Services Running, and Check For Updates stay on the Mac.")
            }
        }
        .navigationTitle("About This Mac")
        .navigationBarTitleDisplayMode(.inline)
    }
}

#if DEBUG
struct PairingScreen: View {
    @Bindable var store: CompanionStore
    @State private var refusal: String?

    var body: some View {
        List {
            Section("Compare These Fingerprints") {
                if let image = FixtureCodeImage.make(
                    CompanionSnapshot.pairingCode(fingerprint: CompanionSnapshot.fixtureHostFingerprint)
                ) {
                    Image(uiImage: image)
                        .interpolation(.none)
                        .resizable()
                        .frame(width: 180, height: 180)
                        .accessibilityLabel("Fixture pairing code")
                }
                fingerprint("Fixture host", CompanionSnapshot.fixtureHostFingerprint)
                fingerprint("This phone", CompanionSnapshot.fixtureDeviceFingerprint)
            }
            Section("Fixture Code") {
                Text(CompanionSnapshot.pairingCode(fingerprint: CompanionSnapshot.fixtureHostFingerprint))
                    .font(.caption.monospaced())
                    .textSelection(.enabled)
                TextField("Paste the code", text: $store.pairingDraft)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Fill Fixture Code") {
                    store.pairingDraft = CompanionSnapshot.pairingCode(
                        fingerprint: CompanionSnapshot.fixtureHostFingerprint
                    )
                }
                .frame(minHeight: 44)
                Button("Pair") {
                    refusal = store.pairFixture()
                }
                .frame(minHeight: 44)
            }
            if let refusal {
                Section {
                    Text(refusal)
                }
            }
        }
        .navigationTitle("Pairing")
        .navigationBarTitleDisplayMode(.inline)
    }

    private func fingerprint(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.headline)
            Text(value)
                .font(.caption.monospaced())
                .textSelection(.enabled)
        }
        .padding(.vertical, 6)
    }
}

enum FixtureCodeImage {
    static func make(_ text: String) -> UIImage? {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(text.utf8)
        guard let output = filter.outputImage else { return nil }
        let scaled = output.transformed(by: CGAffineTransform(scaleX: 8, y: 8))
        guard let cg = CIContext().createCGImage(scaled, from: scaled.extent) else { return nil }
        return UIImage(cgImage: cg)
    }
}
#endif
