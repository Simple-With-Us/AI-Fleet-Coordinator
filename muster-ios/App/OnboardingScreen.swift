import MusterKit
import SwiftUI

/// The first-run explanation a disconnected phone shows instead of an empty screen:
/// what the bridge does, what stays on the Mac, how pairing works, and the honest
/// statement that live pairing needs the bridge, which is off by default.
struct OnboardingScreen: View {
    let store: CompanionStore
    let onDismiss: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: MusterSpacing.large) {
                    MusterCard {
                        VStack(alignment: .leading, spacing: MusterSpacing.small) {
                            Text("Muster Is Not Paired Yet")
                                .font(.title3.bold())
                                .accessibilityAddTraits(.isHeader)
                            Text("This phone shows what your Mac reports.\u{00A0} It starts disconnected and contacts nothing until you pair it.")
                        }
                    }
                    explain(
                        "What Muster Does",
                        "Muster on the Mac watches the Mac, the server and the fleet, and writes down what it finds.\u{00A0} This app shows those reports on your phone or iPad."
                    )
                    explain(
                        "What The Bridge Does",
                        "The bridge is the switch in Muster on the Mac that lets a paired phone ask for a report.\u{00A0} It is off by default, and it stays off until you turn it on there."
                    )
                    explain(
                        "What Stays On The Mac",
                        "Secrets, credentials, repairs and settings stay on the Mac.\u{00A0} This build cannot change anything on the Mac or the server."
                    )
                    explain(
                        "How Pairing Works",
                        "Open Settings \u{25B8} iPhone in Muster on the Mac and show the pairing code.\u{00A0} Scan it here, then compare the full fingerprint with the one the Mac shows.\u{00A0} Pairing finishes only when the bridge is on."
                    )
                    explain(
                        "Right Now",
                        "Live pairing needs the bridge, which is off by default.\u{00A0} This build starts disconnected, contacts nothing and keeps no pairing code."
                    )
                    NavigationLink { pairingScreen } label: {
                        Text("Pair This Device")
                    }
                    .buttonStyle(MusterPrimaryButtonStyle())
                    .accessibilityIdentifier("onboarding.pair")
                    Button("Not Now", action: onDismiss)
                        .buttonStyle(MusterSecondaryButtonStyle())
                        .accessibilityIdentifier("onboarding.dismiss")
                }
                .padding(MusterSpacing.large)
            }
            .navigationTitle("Getting Started")
            .navigationBarTitleDisplayMode(.inline)
        }
    }

    /// The Debug build keeps its fixture pairing screen; Release shows the scanner.
    @ViewBuilder private var pairingScreen: some View {
        #if DEBUG
        PairingScreen(store: store)
        #else
        PairingScanScreen()
        #endif
    }

    private func explain(_ title: String, _ text: String) -> some View {
        MusterCard {
            VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                Text(title)
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
                Text(text)
            }
        }
    }
}

/// The way back to the explanation and the pairing screen once the explanation has been
/// dismissed while the phone is still disconnected.
struct PairingReminderBar: View {
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Label("Pair This Device", systemImage: "qrcode.viewfinder")
                .frame(maxWidth: .infinity, minHeight: 44)
        }
        .buttonStyle(MusterSecondaryButtonStyle())
        .padding(.horizontal, MusterSpacing.large)
        .padding(.vertical, MusterSpacing.small)
        .background(.regularMaterial)
        .accessibilityIdentifier("onboarding.pair")
    }
}
