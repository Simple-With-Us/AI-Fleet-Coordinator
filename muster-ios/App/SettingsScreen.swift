import CoreImage.CIFilterBuiltins
import Foundation
import MusterKit
import SwiftUI
import UIKit

struct SettingsScreen: View {
    @State private var confirmingDisconnect = false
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
            Section("Connection") {
                LabeledContent("Bridge", value: store.snapshot.connection == .disconnected ? "Off" : (store.snapshot.connection == .fixture ? "Fixture" : "Reports"))
                #if DEBUG
                RouteLink(route: .pairing) { Label("Pair With Fixture", systemImage: "qrcode") }
                #else
                Text("The live bridge is not enabled in this build.")
                    .foregroundStyle(.secondary)
                #endif
                if store.snapshot.connection != .disconnected {
                    Button("Disconnect", role: .destructive) { confirmingDisconnect = true }
                        .confirmationDialog("Disconnect This Device?", isPresented: $confirmingDisconnect) {
                            Button("Disconnect", role: .destructive) { store.disconnect() }
                        } message: {
                            Text("Disconnecting clears the current view.  It does not revoke a device or erase receipts.")
                        }
                        .frame(minHeight: 44)
                }
            }
            Section("This Build") {
                RouteLink(route: .about) { Label("About Muster", systemImage: "info.circle") }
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
                Text(emptyAboutMessage)
                    .foregroundStyle(.secondary)
            }
            Section("This Build") {
                LabeledContent("Version", value: Self.marketingVersion)
                LabeledContent("Build", value: Self.buildNumber)
            }
            Section("Kept On The Mac") {
                Text("Folders, Keep Services Running, and Check For Updates stay on the Mac.")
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
                fingerprint("This device", CompanionSnapshot.fixtureDeviceFingerprint)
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
