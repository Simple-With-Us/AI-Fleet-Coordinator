import MusterKit
import SwiftUI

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
