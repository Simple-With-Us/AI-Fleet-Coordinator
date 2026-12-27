import CoreImage.CIFilterBuiltins
import Foundation
import MusterKit
import SwiftUI
import UIKit

@MainActor
struct SettingsScreen: View {
    @State private var confirmingDisconnect = false
    @Bindable var store: CompanionStore
    @Environment(ReadOnlyConnection.self) private var connection

    var body: some View {
        List {
            Section {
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
            } header: {
                MusterSectionHeader("Theme")
            }
            Section {
                LabeledContent("Bridge", value: bridgeStatus)
                #if DEBUG
                RouteLink(route: .pairing) { Label("Pair With Fixture", systemImage: "qrcode") }
                #else
                RouteLink(route: .pairing) {
                    Label(connection.enrolled ? "View Pairing Status" : "Check a Pairing Code",
                          systemImage: connection.enrolled ? "checkmark.shield" : "qrcode.viewfinder")
                }
                Text(connection.enrolled ? connection.status : "Pair with your Mac to receive encrypted health and seat readings.")
                    .font(.subheadline)
                    .foregroundStyle(MusterColor.metadata)
                Toggle("Preview Sample Data", isOn: previewBinding)
                    .disabled(connection.enrolled || store.isAuthenticating || store.inFlight || store.snapshot.connection == .reported)
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("settings.samplePreview")
                Text("Explore every panel with sample data.  Sample actions stay on this device.")
                    .font(.footnote)
                    .foregroundStyle(MusterColor.metadata)
                #endif
                if connection.enrolled || (store.snapshot.connection != .disconnected && !store.samplePreviewActive) {
                    Button("Disconnect", role: .destructive) { confirmingDisconnect = true }
                        .confirmationDialog("Disconnect This Device?", isPresented: $confirmingDisconnect) {
                            Button("Disconnect", role: .destructive) {
                                Task {
                                    if connection.enrolled { await connection.forget(store) }
                                    else { await store.disconnect() }
                                }
                            }
                        } message: {
                            Text("This deletes enrollment and cached readings from this device.  The fleet still trusts it until the owner revokes access.  You’ll need the owner’s help to reconnect.")
                        }
                        .frame(minHeight: 44)
                }
            } header: {
                MusterSectionHeader("Connection")
            }
            Section {
                RouteLink(route: .about) { Label("About Muster", systemImage: "info.circle") }
                Text("Muster for iPhone and iPad")
                Text("Live machine control is not in this build.")
                    .font(.subheadline)
                    .foregroundStyle(MusterColor.metadata)
            } header: {
                MusterSectionHeader("This Build")
            }
        }
        .navigationTitle("Settings")
        .navigationBarTitleDisplayMode(.inline)
    }

    private var bridgeStatus: String {
        switch store.snapshot.connection {
        case .disconnected: connection.enrolled ? "Awaiting Readings" : "Off"
        case .fixture: store.samplePreviewActive ? "Sample Preview" : "Sample Data"
        case .reported: "Reports"
        }
    }

    /// The preview toggle follows what the store actually shows, so a refused start
    /// leaves the switch off instead of claiming a sample host that is not there.
    #if !DEBUG
    private var previewBinding: Binding<Bool> {
        Binding(
            get: { store.samplePreviewActive },
            set: { isOn in
                if isOn {
                    store.startSamplePreview()
                } else {
                    store.stopSamplePreview()
                }
            }
        )
    }
    #endif
}

@MainActor
struct AboutScreen: View {
    @Bindable var store: CompanionStore

    var body: some View {
        List {
            ForEach(store.snapshot.about) { row in
                ReadingLine(title: row.title, detail: row.detail, state: row.state, source: row.source)
            }
            if store.snapshot.about.isEmpty {
                Text(emptyAboutMessage)
                    .foregroundStyle(MusterColor.metadata)
            }
            Section {
                LabeledContent("Version", value: Self.marketingVersion)
                LabeledContent("Build", value: Self.buildNumber)
            } header: {
                MusterSectionHeader("This Build")
            }
            Section {
                Text("Folders, Keep Services Running, and Check For Updates stay on the Mac.")
            } header: {
                MusterSectionHeader("Kept On The Mac")
            }
        }
        .navigationTitle("About Muster")
        .navigationBarTitleDisplayMode(.inline)
    }

    private var emptyAboutMessage: String {
        store.snapshot.connection == .disconnected
            ? "No paired host"
            : "Connected, but this report lists no host details."
    }

    private static var marketingVersion: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) ?? "Unknown"
    }

    private static var buildNumber: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String) ?? "Unknown"
    }
}

#if DEBUG
@MainActor
struct PairingScreen: View {
    @Bindable var store: CompanionStore
    @State private var refusal: String?

    var body: some View {
        List {
            Section {
                if let image = FixtureCodeImage.make(
                    CompanionSnapshot.pairingCode(fingerprint: CompanionSnapshot.fixtureHostFingerprint)
                ) {
                    Image(uiImage: image)
                        .interpolation(.none)
                        .resizable()
                        .frame(width: 180, height: 180)
                        .accessibilityLabel("Fixture pairing code")
                }
                fingerprint("Fixture Host", CompanionSnapshot.fixtureHostFingerprint)
                fingerprint("This Device", CompanionSnapshot.fixtureDeviceFingerprint)
            } header: {
                MusterSectionHeader("Compare These Fingerprints")
            }
            Section {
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
            } header: {
                MusterSectionHeader("Fixture Code")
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
        VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
            Text(title).font(.headline)
            Text(value)
                .font(.caption.monospaced())
                .textSelection(.enabled)
        }
        .padding(.vertical, MusterSpacing.xSmall)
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
