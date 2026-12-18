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
        StaticConfiguration(kind: "MusterFleetGlance", provider: FleetGlanceProvider()) { entry in
            VStack(alignment: .leading, spacing: 8) {
                Label("Fleet Status", systemImage: "rectangle.3.group")
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
                switch entry.status {
                case .unavailable:
                    Label("No Live Connection", systemImage: "wifi.slash")
                        .font(.subheadline)
                    helper("Open Muster to check your fleet.")
                case .expired:
                    Label("Summary Expired", systemImage: "clock.badge.exclamationmark")
                        .font(.subheadline)
                    helper("Open Muster for a current summary.")
                case .fixture(let count, let collectedAt):
                    Label(count == 1 ? "1 Pending Action" : "\(count) Pending Actions", systemImage: "clock")
                        .font(.subheadline)
                    (Text("Fixture · ") + Text(collectedAt, style: .relative))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
            .containerBackground(.background, for: .widget)
        }
        .configurationDisplayName("Fleet Status")
        .description("A glance at Muster’s connection.")
        .supportedFamilies([.systemSmall, .systemMedium])
    }

    private func helper(_ message: String) -> some View {
        Text(message).font(.caption).foregroundStyle(.secondary)
    }
}

private struct FleetGlanceProvider: TimelineProvider {
    enum Status {
        case unavailable
        case expired
        case fixture(Int, Date)
    }

    struct Entry: TimelineEntry {
        let date: Date
        let status: Status
    }

    func placeholder(in context: Context) -> Entry { Entry(date: .now, status: .unavailable) }

    func getSnapshot(in context: Context, completion: @escaping (Entry) -> Void) {
        completion(entries(at: .now)[0])
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<Entry>) -> Void) {
        completion(Timeline(entries: entries(at: .now), policy: .never))
    }

    private func entries(at date: Date) -> [Entry] {
        #if DEBUG
        if let summary = FixtureWidgetSummary.read(), summary.collectedAt <= date {
            if summary.isCurrent(at: date) {
                return [
                    Entry(date: date, status: .fixture(summary.pendingCount, summary.collectedAt)),
                    Entry(date: summary.expiresAt, status: .expired),
                ]
            }
            return [Entry(date: date, status: .expired)]
        }
        #endif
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
