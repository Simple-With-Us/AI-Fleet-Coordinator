import MusterKit
import SwiftUI
import UIKit

/// The spacing scale.  Every gap and inset in the app comes from one of these.
enum MusterSpacing {
    static let xSmall: CGFloat = 4
    static let small: CGFloat = 8
    static let medium: CGFloat = 12
    static let large: CGFloat = 16
    static let xLarge: CGFloat = 24
}

/// The corner radii.  Cards use the larger one, controls the smaller one.
enum MusterRadius {
    static let card: CGFloat = 16
    static let control: CGFloat = 12
}

enum MusterColor {
    /// The surface grouped content sits on.
    static let card = Color(uiColor: .secondarySystemGroupedBackground)
    /// The background behind cards and grouped lists.
    static let groupedBackground = Color(uiColor: .systemGroupedBackground)
    /// Secondary text, metadata included.  This keeps at least 7:1 contrast in
    /// light and dark, where `.secondary` at caption size is about 3.5:1.
    static let metadata = Color.primary.opacity(0.65)
}

/// One status color per appearance, without an asset catalog.
private func musterAdaptive(light: UIColor, dark: UIColor) -> Color {
    Color(uiColor: UIColor(dynamicProvider: { traits in
        traits.userInterfaceStyle == .dark ? dark : light
    }))
}

/// One status vocabulary for readings, seat evidence and receipts.  Every surface
/// maps its own state through this, so one meaning can never show two colors.
struct MusterStatusStyle {
    enum Tone {
        case healthy, attention, neutral, covered

        /// The status color itself.
        var color: Color {
            switch self {
            case .healthy: return .green
            case .attention: return .orange
            case .neutral: return .secondary
            case .covered: return .indigo
            }
        }

        /// What a pill puts behind the status color: about 14% opacity.
        var fill: Color { color.opacity(0.14) }

        /// The status color in the variant that reads as text on the fill.
        var legible: Color {
            switch self {
            case .healthy:
                return musterAdaptive(light: UIColor(red: 0.05, green: 0.42, blue: 0.10, alpha: 1), dark: .systemGreen)
            case .attention:
                return musterAdaptive(light: UIColor(red: 0.62, green: 0.27, blue: 0.0, alpha: 1), dark: .systemOrange)
            case .neutral:
                return MusterColor.metadata
            case .covered:
                return musterAdaptive(light: UIColor(red: 0.30, green: 0.28, blue: 0.72, alpha: 1),
                                      dark: UIColor(red: 0.60, green: 0.58, blue: 1.0, alpha: 1))
            }
        }
    }

    let tone: Tone
    let symbol: String
    let title: String

    init(tone: Tone, symbol: String, title: String) {
        self.tone = tone
        self.symbol = symbol
        self.title = title
    }
}

extension MusterStatusStyle {
    init(_ state: ReadingState) {
        switch state {
        case .healthy: self.init(tone: .healthy, symbol: state.systemImage, title: state.title)
        case .attention: self.init(tone: .attention, symbol: state.systemImage, title: state.title)
        case .unavailable: self.init(tone: .neutral, symbol: state.systemImage, title: state.title)
        }
    }

    init(_ state: SeatEvidenceState) {
        switch state {
        case .passed: self.init(tone: .healthy, symbol: "checkmark.circle", title: state.title)
        case .drift: self.init(tone: .attention, symbol: "arrow.left.arrow.right.circle", title: state.title)
        case .missing: self.init(tone: .attention, symbol: "minus.circle", title: state.title)
        case .unproven: self.init(tone: .neutral, symbol: "questionmark.diamond", title: state.title)
        case .unsupported: self.init(tone: .neutral, symbol: "slash.circle", title: state.title)
        case .unknown: self.init(tone: .neutral, symbol: "questionmark.circle", title: state.title)
        case .covered: self.init(tone: .covered, symbol: "shield", title: state.title)
        }
    }

    init(_ outcome: ActionReceipt.Outcome) {
        switch outcome {
        case .inFlight: self.init(tone: .neutral, symbol: "clock", title: outcome.title)
        case .submitted: self.init(tone: .attention, symbol: "paperplane", title: outcome.title)
        case .unknown: self.init(tone: .neutral, symbol: "questionmark.circle", title: outcome.title)
        case .completed: self.init(tone: .healthy, symbol: "checkmark.circle", title: outcome.title)
        case .refused: self.init(tone: .attention, symbol: "hand.raised", title: outcome.title)
        case .failed: self.init(tone: .attention, symbol: "exclamationmark.circle", title: outcome.title)
        }
    }
}

/// The one way the app shows a status: a tinted capsule with its symbol and title.
struct StatusPill: View {
    let style: MusterStatusStyle

    var body: some View {
        HStack(spacing: MusterSpacing.xSmall) {
            Image(systemName: style.symbol)
                .accessibilityHidden(true)
            Text(style.title)
                .font(.footnote.weight(.medium))
        }
        .foregroundStyle(style.tone.legible)
        .padding(.horizontal, MusterSpacing.small)
        .padding(.vertical, MusterSpacing.xSmall)
        .frame(minHeight: 28)
        .background(style.tone.fill, in: Capsule())
        .accessibilityElement(children: .combine)
    }
}

/// The surface for grouped content that sits inside a list.
struct MusterCard<Content: View>: View {
    @ViewBuilder let content: () -> Content

    var body: some View {
        content()
            .padding(MusterSpacing.medium)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(MusterColor.card)
            .clipShape(.rect(cornerRadius: MusterRadius.card, style: .continuous))
    }
}

/// The one row anatomy for a reading, a receipt and a check: a title, its status,
/// a detail line and a metadata line.
struct MusterRow<Status: View, Extra: View>: View {
    private let title: String
    private let detail: String?
    private let metadata: String?
    private let status: () -> Status
    private let extra: () -> Extra

    init(title: String, detail: String? = nil, metadata: String? = nil,
         @ViewBuilder status: @escaping () -> Status,
         @ViewBuilder extra: @escaping () -> Extra) {
        self.title = title
        self.detail = detail
        self.metadata = metadata
        self.status = status
        self.extra = extra
    }

    var body: some View {
        VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
            if !title.isEmpty {
                Text(title).font(.headline)
            }
            status()
            if let text = detail, !text.isEmpty {
                Text(text)
                    .font(.subheadline)
                    .foregroundStyle(MusterColor.metadata)
            }
            if let line = metadata, !line.isEmpty {
                Text(line)
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(MusterColor.metadata)
            }
            extra()
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}

extension MusterRow where Extra == EmptyView {
    init(title: String, detail: String? = nil, metadata: String? = nil,
         @ViewBuilder status: @escaping () -> Status) {
        self.init(title: title, detail: detail, metadata: metadata, status: status, extra: { EmptyView() })
    }
}

/// The one heading for a group of rows.
struct MusterSectionHeader: View {
    let title: String

    init(_ title: String) {
        self.title = title
    }

    var body: some View {
        Text(title)
            .font(.footnote.weight(.semibold))
            .foregroundStyle(MusterColor.metadata)
            .accessibilityAddTraits(.isHeader)
    }
}

/// The one primary action on a screen: filled, with a white label.  The caller passes
/// `isEnabled`, because a ButtonStyle cannot read the environment's value reliably.
struct MusterPrimaryButtonStyle: ButtonStyle {
    var isEnabled: Bool = true

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.headline)
            .foregroundStyle(.white)
            .frame(maxWidth: .infinity, minHeight: 50)
            .background(Color.accentColor.opacity(configuration.isPressed ? 0.75 : 1),
                        in: RoundedRectangle(cornerRadius: MusterRadius.control, style: .continuous))
            .opacity(isEnabled ? 1 : 0.5)
            .contentShape(Rectangle())
    }
}

/// A secondary action: tinted text on a subtle fill.  The caller passes `isEnabled`.
struct MusterSecondaryButtonStyle: ButtonStyle {
    var isEnabled: Bool = true

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.headline)
            .foregroundStyle(Color.accentColor)
            .frame(maxWidth: .infinity, minHeight: 50)
            .background(Color.accentColor.opacity(configuration.isPressed ? 0.22 : 0.12),
                        in: RoundedRectangle(cornerRadius: MusterRadius.control, style: .continuous))
            .opacity(isEnabled ? 1 : 0.5)
            .contentShape(Rectangle())
    }
}
