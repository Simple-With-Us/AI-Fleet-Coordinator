import MusterKit
import SwiftUI

struct StatusLabel: View {
    let state: ReadingState

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 5) {
            Image(systemName: state.systemImage)
                .foregroundStyle(color)
                .accessibilityHidden(true)
            Text(state.title)
                .foregroundStyle(.primary)
        }
        .accessibilityElement(children: .combine)
    }

    private var color: Color {
        switch state {
        case .healthy: return .green
        case .attention: return .orange
        case .unavailable: return .secondary
        }
    }
}

struct ReadingLine: View {
    let title: String
    let detail: String
    let state: ReadingState
    let source: String

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.headline)
            StatusLabel(state: state).font(.subheadline.weight(.medium))
            Text(detail)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            Text(source)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .padding(.vertical, 4)
        .frame(minHeight: 44, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}

struct OfferButton: View {
    let offer: ControlOffer
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 2) {
                Text(offer.title).foregroundStyle(.tint)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Text(reason)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.vertical, 8)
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
            .foregroundStyle(.secondary)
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
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityElement(children: .combine)
        }
    }
}
