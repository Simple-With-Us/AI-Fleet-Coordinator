import MusterKit
import SwiftUI

struct StatusLabel: View {
    let state: ReadingState

    var body: some View {
        Label(state.title, systemImage: state.systemImage)
            .foregroundStyle(color)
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
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Text(title).font(.headline).fixedSize()
                    Spacer(minLength: 8)
                    StatusLabel(state: state).font(.subheadline.weight(.medium)).fixedSize()
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text(title).font(.headline)
                    StatusLabel(state: state).font(.subheadline.weight(.medium))
                }
            }
            Text(detail)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            Text(source)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .padding(.vertical, 4)
        .frame(minHeight: 44, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

struct OfferButton: View {
    let offer: ControlOffer
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 2) {
                Text(offer.title)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Text(reason)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.vertical, 8)
            .frame(minHeight: 44, alignment: .leading)
        }
        .buttonStyle(.bordered)
        .accessibilityIdentifier("offer." + offer.id.replacingOccurrences(of: "/", with: "."))
        .disabled(!offer.canRun)
    }

    private var reason: String {
        if case .notRemote(let reason) = offer.kind { return reason }
        return offer.risk
    }
}
