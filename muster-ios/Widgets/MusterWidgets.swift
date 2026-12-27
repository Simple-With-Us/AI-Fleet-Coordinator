import ActivityKit
import MusterKit
import SwiftUI
import WidgetKit

@main
struct MusterWidgets: WidgetBundle {
    var body: some Widget {
        FleetGlance()
        ReceiptProgressWidget()
    }
}

private struct FleetGlance: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: FleetWidgetSummary.kind, provider: FleetGlanceProvider()) { entry in
            FleetGlanceView(entry: entry)
        }
        .configurationDisplayName("Fleet Status")
        .description("A glance at Muster’s connection.")
        .supportedFamilies([.systemSmall, .systemMedium])
    }
}

/// One place's word: a status symbol and its state in words, never color alone.
private struct PlaceLine: View {
    let name: String
    let word: String
    let symbol: String
    let stateTitle: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 4) {
                Image(systemName: symbol)
                    .accessibilityLabel(stateTitle)
                Text(name)
                    .fontWeight(.semibold)
                Text(stateTitle)
                    .foregroundStyle(.secondary)
            }
            .font(.caption)
            .lineLimit(1)
            Text(word)
                .font(.subheadline)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
        }
        .accessibilityElement(children: .combine)
    }
}

private struct FleetGlanceView: View {
    let entry: FleetGlanceProvider.Entry
    @Environment(\.widgetFamily) private var family

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("Fleet Status", systemImage: "rectangle.3.group")
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            content
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        .containerBackground(.background, for: .widget)
    }

    @ViewBuilder
    private var content: some View {
        switch entry.status {
        case .preview:
            preview
        case .unavailable:
            Label("Summary Unavailable", systemImage: "info.circle")
                .font(.subheadline)
            helper("Unlock or open Muster to check your fleet.")
        case .expired:
            Label("Summary Expired", systemImage: "clock.badge.exclamationmark")
                .font(.subheadline)
                .privacySensitive()
            helper("Open Muster for a current summary.")
        case .summary(let summary):
            summaryContent(summary)
                .privacySensitive()
        }
    }

    /// The place words and the count a current summary carries.
    @ViewBuilder
    private func summaryContent(_ summary: FleetWidgetSummary) -> some View {
        if summary.macWord == nil && summary.serverWord == nil {
            // A file an older build wrote carries the report status and its time only.
            VStack(alignment: .leading, spacing: 8) {
                summaryLabel(summary)
                    .font(.subheadline)
                Text(summary.collectedAt, style: .relative)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                places(
                    macWord: summary.macWord, macState: summary.macState,
                    serverWord: summary.serverWord, serverState: summary.serverState
                )
                #if DEBUG
                if let pending = summary.samplePending, pending > 0 {
                    Label("\(pending) Pending", systemImage: "clock")
                        .font(.caption)
                        .lineLimit(1)
                }
                #endif
                if let count = summary.openAttentionCount, count > 0 {
                    Label(count == 1 ? "1 Open Alert" : "\(count) Open Alerts",
                          systemImage: "exclamationmark.triangle")
                        .font(.caption)
                        .lineLimit(1)
                }
                Text(summary.collectedAt, style: .relative)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    /// The gallery preview: redacted sample words, never a reading from the phone.
    @ViewBuilder
    private var preview: some View {
        VStack(alignment: .leading, spacing: 6) {
            places(
                macWord: "Report Current", macState: .healthy,
                serverWord: "Reported Exceptions", serverState: .attention
            )
            Label("3 Open Alerts", systemImage: "exclamationmark.triangle")
                .font(.caption)
                .lineLimit(1)
            Text("Preview · Sample Values")
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
    }

    /// The medium family shows the two places side by side; the small family stacks them.
    @ViewBuilder
    private func places(
        macWord: String?, macState: FleetWidgetSummary.PlaceState?,
        serverWord: String?, serverState: FleetWidgetSummary.PlaceState?
    ) -> some View {
        if family == .systemMedium {
            HStack(alignment: .top, spacing: 12) {
                place("Mac", macWord, macState)
                    .frame(maxWidth: .infinity, alignment: .leading)
                place("Server", serverWord, serverState)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                place("Mac", macWord, macState)
                place("Server", serverWord, serverState)
            }
        }
    }

    private func place(
        _ name: String, _ word: String?, _ state: FleetWidgetSummary.PlaceState?
    ) -> PlaceLine {
        PlaceLine(
            name: name,
            word: word ?? "Not Reported",
            symbol: state?.systemImage ?? "questionmark.circle",
            stateTitle: state?.title ?? "Not Known"
        )
    }

    @ViewBuilder
    private func summaryLabel(_ summary: FleetWidgetSummary) -> some View {
        switch summary.status {
        case .reported:
            Label("Server Report Received", systemImage: "doc.badge.clock")
        case .attention:
            Label("Server Reported Issues", systemImage: "exclamationmark.triangle")
        case .incomplete:
            Label("Server Report Incomplete", systemImage: "doc.badge.ellipsis")
        #if DEBUG
        case .sample(let count):
            Label("Sample · \(count) Pending", systemImage: "clock")
        #endif
        }
    }

    private func helper(_ message: String) -> some View {
        Text(message).font(.caption).foregroundStyle(.secondary)
    }
}

private struct FleetGlanceProvider: TimelineProvider {
    enum Status {
        case preview
        case unavailable
        case expired
        case summary(FleetWidgetSummary)
    }

    struct Entry: TimelineEntry {
        let date: Date
        let status: Status
    }

    func placeholder(in context: Context) -> Entry { Entry(date: .now, status: .preview) }

    func getSnapshot(in context: Context, completion: @escaping (Entry) -> Void) {
        completion(context.isPreview ? placeholder(in: context) : entries(at: .now)[0])
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<Entry>) -> Void) {
        completion(Timeline(entries: entries(at: .now), policy: .never))
    }

    private func entries(at date: Date) -> [Entry] {
        if let summary = FleetWidgetSummary.read(), summary.collectedAt <= date {
            if summary.isCurrent(at: date) {
                return [
                    Entry(date: date, status: .summary(summary)),
                    Entry(date: summary.expiresAt, status: .expired),
                ]
            }
            return [Entry(date: date, status: .expired)]
        }
        return [Entry(date: date, status: .unavailable)]
    }
}

private struct ReceiptProgressWidget: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ReceiptActivityAttributes.self) { context in
            VStack(alignment: .leading, spacing: 4) {
                Label("Muster", systemImage: "clock.arrow.circlepath")
                    .font(.headline)
                Text(statusTitle(stale: context.isStale))
                    .font(.subheadline)
                if !context.isStale {
                    Text("Open Muster to check the result.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .padding()
            .frame(maxWidth: .infinity, alignment: .leading)
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Label("Muster", systemImage: "clock.arrow.circlepath")
                        .font(.headline)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    Text(statusTitle(stale: context.isStale))
                        .font(.subheadline)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            } compactLeading: {
                Image(systemName: "clock.arrow.circlepath")
                    .accessibilityLabel("Muster")
            } compactTrailing: {
                Image(systemName: context.isStale ? "exclamationmark.circle" : "ellipsis")
                    .accessibilityLabel(statusTitle(stale: context.isStale))
            } minimal: {
                Image(systemName: context.isStale ? "exclamationmark.circle" : "clock.arrow.circlepath")
                    .accessibilityLabel(statusTitle(stale: context.isStale))
            }
        }
    }

    private func statusTitle(stale: Bool) -> String {
        stale ? "Open Muster To Check Status" : "Action Status Pending"
    }
}
