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
            List {
                if snapshot.isSample {
                    Label("Sample data only. No fleet connection.", systemImage: "info.circle")
                } else {
                    Label("No fleet connection", systemImage: "info.circle")
                }

                Section("Health") {
                    statusRow("Mac", state: snapshot.mac)
                    VStack(alignment: .leading, spacing: 4) {
                        statusRow("Server", state: snapshot.server)
                        if snapshot.isSample {
                            Text("Example of data reported by the server")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }

                readings("Services", rows: snapshot.services)
                readings("Seats", rows: snapshot.seats)
            }
            .navigationTitle("Muster")
        }
    }

    private func readings(_ title: LocalizedStringKey, rows: [FleetSnapshot.Reading]) -> some View {
        Section(title) {
            if rows.isEmpty {
                Text("No readings").foregroundStyle(.secondary)
            } else {
                ForEach(rows) { row in statusRow(row.title, state: row.state) }
            }
        }
    }

    private func statusRow(_ title: String, state: FleetSnapshot.State) -> some View {
        LabeledContent {
            switch state {
            case .healthy: Label("OK", systemImage: "checkmark.circle")
            case .attention: Label("Needs attention", systemImage: "exclamationmark.circle")
            case .unavailable: Label("Unavailable", systemImage: "minus.circle")
            }
        } label: {
            Text(title)
        }
    }
}
