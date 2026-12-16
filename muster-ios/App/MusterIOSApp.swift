import MusterKit
import SwiftUI

@main
struct MusterIOSApp: App {
    var body: some Scene {
        WindowGroup {
            FleetOverview(snapshot: Self.initialSnapshot)
        }
    }

    private static var initialSnapshot: FleetSnapshot {
        #if DEBUG
        return .sample
        #else
        return .disconnected
        #endif
    }
}

private struct FleetOverview: View {
    let snapshot: FleetSnapshot

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    Label {
                        Text(snapshot.isSample ? "Sample data only. No fleet connection." : "No fleet connection")
                    } icon: {
                        Image(systemName: "info.circle")
                    }
                    .padding(14)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(cardBackground, in: RoundedRectangle(cornerRadius: 14))

                    group("Health") {
                        statusRow("Mac", state: snapshot.mac)
                        Divider()
                        statusRow("Server", state: snapshot.server)
                    }
                    if snapshot.isSample {
                        Text("Example of data reported by the server")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    readings("Services", rows: snapshot.services)
                    readings("Seats", rows: snapshot.seats)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .frame(maxWidth: 650)
                .frame(maxWidth: .infinity)
            }
            .background(Color(uiColor: .systemGroupedBackground))
            .navigationTitle("Muster")
        }
    }

    private var cardBackground: Color {
        Color(uiColor: .secondarySystemGroupedBackground)
    }

    private func group<Content: View>(
        _ title: LocalizedStringKey, @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            VStack(alignment: .leading, spacing: 0, content: content)
                .padding(.horizontal, 14)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(cardBackground, in: RoundedRectangle(cornerRadius: 14))
        }
    }

    private func readings(_ title: LocalizedStringKey, rows: [FleetSnapshot.Reading]) -> some View {
        group(title) {
            if rows.isEmpty {
                Text("No readings")
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 10)
                    .frame(minHeight: 44)
            } else {
                ForEach(rows) { row in
                    if row.id != rows.first?.id { Divider() }
                    statusRow(row.title, state: row.state)
                }
            }
        }
    }

    private func statusRow(_ title: String, state: FleetSnapshot.State) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(title).fixedSize()
                Spacer(minLength: 0)
                status(state).fixedSize()
            }
            VStack(alignment: .leading, spacing: 4) {
                Text(title)
                status(state)
            }
        }
        .padding(.vertical, 10)
        .frame(minHeight: 44, alignment: .leading)
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private func status(_ state: FleetSnapshot.State) -> some View {
        switch state {
        case .healthy: Label("OK", systemImage: "checkmark.circle")
        case .attention: Label("Needs attention", systemImage: "exclamationmark.circle")
        case .unavailable: Label("Unavailable", systemImage: "minus.circle")
        }
    }
}
