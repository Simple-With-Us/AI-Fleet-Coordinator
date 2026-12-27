import MusterKit
import SwiftUI

/// Two local paths are available before the live bridge is connected.
@MainActor
struct OnboardingScreen: View {
    let store: CompanionStore
    @Environment(ReadOnlyConnection.self) private var connection
    let onDismiss: () -> Void
    @State private var unavailable = false

    var body: some View {
        NavigationStack {
            Group {
                if connection.enrolled {
                    pairingScreen
                } else {
                    welcome
                }
            }
            .navigationTitle(connection.enrolled ? "Pairing Status" : "Getting Started")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(connection.enrolled ? "Done" : "Not Now", action: onDismiss)
                        .accessibilityIdentifier("onboarding.dismiss")
                }
            }
        }
    }

    private var welcome: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: MusterSpacing.large) {
                Image(systemName: "macbook.and.iphone")
                    .font(.largeTitle)
                    .foregroundStyle(Color.accentColor)
                    .accessibilityHidden(true)
                Text("Welcome to Muster")
                    .font(.largeTitle.bold())
                    .accessibilityAddTraits(.isHeader)
                Text("Check your Mac, server and fleet in one place.  Explore a sample fleet to see what needs attention and review what happened.")
                #if !DEBUG
                Button {
                    store.startSamplePreview()
                    if store.samplePreviewActive { onDismiss() }
                    else { unavailable = true }
                } label: {
                    Label("Explore Sample Data", systemImage: "play.circle.fill")
                }
                .buttonStyle(MusterPrimaryButtonStyle())
                .accessibilityIdentifier("onboarding.preview")
                if unavailable {
                    Text("Finish the current session before starting a preview.")
                        .foregroundStyle(MusterColor.metadata)
                }
                Text("Sample actions run locally.  You can end the preview at any time.")
                    .font(.subheadline)
                    .foregroundStyle(MusterColor.metadata)
                #endif
                MusterCard {
                    VStack(alignment: .leading, spacing: MusterSpacing.small) {
                        Text("Have a Code From Your Mac?")
                            .font(.headline)
                            .accessibilityAddTraits(.isHeader)
                        #if DEBUG
                        Text("Use the fixture code to reconnect to the sample fleet.")
                        #else
                        Text("Scan or paste a code, compare fingerprints with your Mac, and choose whether to receive read-only health and seat status.")
                        #endif
                        NavigationLink { pairingScreen } label: {
                            #if DEBUG
                            Label("Pair With Fixture", systemImage: "qrcode")
                            #else
                            Label("Check a Pairing Code", systemImage: "qrcode.viewfinder")
                            #endif
                        }
                        .buttonStyle(MusterSecondaryButtonStyle())
                        .accessibilityIdentifier("onboarding.pair")
                    }
                }
            }
            .frame(maxWidth: 520, alignment: .leading)
            .padding(MusterSpacing.large)
            .frame(maxWidth: .infinity)
        }
    }

    /// The Debug build keeps its fixture pairing screen; Release shows the scanner.
    @ViewBuilder private var pairingScreen: some View {
        #if DEBUG
        PairingScreen(store: store)
        #else
        PairingScanScreen(store: store)
        #endif
    }
}

/// The way back to the explanation and the pairing screen once the explanation has been
/// dismissed while the phone is still disconnected.
struct PairingReminderBar: View {
    let action: () -> Void
    @Environment(ReadOnlyConnection.self) private var connection

    var body: some View {
        Button(action: action) {
            Label(connection.enrolled ? "View Pairing Status" : "Get Started",
                  systemImage: connection.enrolled ? "checkmark.shield" : "arrow.right.circle")
                .frame(maxWidth: .infinity, minHeight: 44)
        }
        .buttonStyle(MusterSecondaryButtonStyle())
        .padding(.horizontal, MusterSpacing.large)
        .padding(.vertical, MusterSpacing.small)
        .background(.regularMaterial)
        .accessibilityIdentifier("onboarding.reopen")
    }
}
