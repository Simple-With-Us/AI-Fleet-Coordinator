import MusterKit
import SwiftUI
import UIKit

struct StatusLabel: View {
    let state: ReadingState

    var body: some View {
        StatusPill(style: MusterStatusStyle(state))
    }
}

struct ReadingLine: View {
    let title: String
    let detail: String
    let state: ReadingState
    let source: String

    var body: some View {
        MusterRow(title: title, detail: detail, metadata: source) {
            StatusPill(style: MusterStatusStyle(state))
        }
    }
}

struct OfferButton: View {
    let offer: ControlOffer
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                Text(offer.title).foregroundStyle(.tint)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Text(reason)
                    .font(.caption)
                    .foregroundStyle(MusterColor.metadata)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.vertical, MusterSpacing.small)
            .frame(minHeight: 44, alignment: .leading)
        }
        .buttonStyle(.plain)
        .contentShape(Rectangle())
        .accessibilityIdentifier("offer." + offer.id.replacingOccurrences(of: "/", with: "."))
        .disabled(!offer.canRun)
    }

    private var reason: String {
        if case .notRemote(let reason) = offer.kind { return reason }
        return offer.risk
    }
}

/// What a panel screen says about the report it is showing.
struct PanelBanner: View {
    let state: PanelState
    let text: String

    var body: some View {
        Label(text, systemImage: symbol)
            .font(.footnote)
            .foregroundStyle(MusterColor.metadata)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityElement(children: .combine)
    }

    private var symbol: String {
        switch state {
        case .loading: return "arrow.clockwise"
        case .empty: return "tray"
        case .stale: return "clock.badge.exclamationmark"
        case .error: return "exclamationmark.triangle"
        case .content: return "info.circle"
        }
    }
}

/// What the last refresh attempt said, including the next time one is allowed.
struct RefreshNotice: View {
    let store: CompanionStore

    var body: some View {
        if let notice = store.refreshNotice {
            Label(notice, systemImage: "clock.badge.exclamationmark")
                .font(.footnote)
                .foregroundStyle(MusterColor.metadata)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityElement(children: .combine)
        }
    }
}

/// The Refresh control every screen with a read verb shares.  It shows progress while a
/// read runs and stays disabled while the phone cannot start one.  A refused or
/// budgeted ask still runs, and the refresh notice says when the next one is allowed.
struct RefreshButton: View {
    let store: CompanionStore
    let kind: RefreshKind

    var body: some View {
        Button {
            Task { await store.refreshNow(kind) }
        } label: {
            if store.refreshInFlight {
                ProgressView()
            } else {
                Label("Refresh", systemImage: "arrow.clockwise")
            }
        }
        .accessibilityLabel("Refresh")
        .disabled(!store.canRefresh)
    }
}

/// The text an action or a read produced, in a sheet that scrolls, selects and copies it.
/// The store builds `resultText` and `ephemeral`; this sheet only shows them.
struct ResultLogSheet: View {
    let store: CompanionStore

    private var text: String {
        [store.resultText, store.ephemeral].compactMap { $0 }.joined(separator: "\n\n")
    }

    /// The store keeps a read's log text apart from its summary, so the sheet names
    /// which of the two it is showing rather than naming the app.
    private var title: String { store.ephemeral == nil ? "Action Result" : "Log Output" }

    var body: some View {
        NavigationStack {
            ScrollView {
                Text(text)
                    .font(.callout.monospaced())
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(MusterSpacing.large)
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("Copy") { UIPasteboard.general.string = text }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { store.dismissResult() }
                }
            }
        }
        .privacySensitive()
    }
}
