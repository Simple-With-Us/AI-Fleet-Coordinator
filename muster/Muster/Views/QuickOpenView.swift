import SwiftUI

/// The focused-scene value that lets the Go menu open Quick Open in the key window.
private struct QuickOpenShownKey: FocusedValueKey {
    typealias Value = Binding<Bool>
}

extension FocusedValues {
    var quickOpenShown: Binding<Bool>? {
        get { self[QuickOpenShownKey.self] }
        set { self[QuickOpenShownKey.self] = newValue }
    }
}

/// Command-K:  type a panel's name or a word that goes with it, and Return opens it.
///
/// The counts are the sidebar's own badges, handed in, so this view reads nothing.
struct QuickOpenView: View {
    let attention: [MusterDestination: PanelAttention]
    let onChoose: (MusterDestination) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var highlighted = 0
    @FocusState private var fieldFocused: Bool

    var body: some View {
        let results = QuickOpenSearch.results(query)
        VStack(spacing: 0) {
            searchField(results: results)
            Divider()
            if results.isEmpty {
                ContentUnavailableView(
                    "No Matching Panels",
                    systemImage: "magnifyingglass",
                    description: Text("Search by panel name, topic, or host.")
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollViewReader { proxy in
                    List {
                        ForEach(Array(results.enumerated()), id: \.element) { index, destination in
                            resultButton(destination, selected: index == highlighted)
                                .id(destination)
                        }
                    }
                    .listStyle(.plain)
                    .onChange(of: highlighted) { _, index in
                        if results.indices.contains(index) { proxy.scrollTo(results[index]) }
                    }
                    .onChange(of: query) { _, _ in
                        if let first = results.first { proxy.scrollTo(first, anchor: .top) }
                    }
                }
            }
            Divider()
            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(12)
        }
        .frame(width: 480, height: 412)
        .onAppear { fieldFocused = true }
        .onChange(of: query) { _, _ in highlighted = 0 }
        .onExitCommand { dismiss() }
    }

    private func searchField(results: [MusterDestination]) -> some View {
        HStack(spacing: 10) {
            Image(systemName: "magnifyingglass")
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            TextField("Find A Panel", text: $query)
                .textFieldStyle(.plain)
                .focused($fieldFocused)
                // The search field keeps focus while the arrows move the result highlight.
                .onKeyPress(.downArrow) {
                    highlighted = min(highlighted + 1, max(results.count - 1, 0))
                    return .handled
                }
                .onKeyPress(.upArrow) {
                    highlighted = max(highlighted - 1, 0)
                    return .handled
                }
                .onSubmit {
                    if results.indices.contains(highlighted) { choose(results[highlighted]) }
                }
            if !query.isEmpty {
                Button("Clear Search", systemImage: "xmark.circle.fill") {
                    query = ""
                    fieldFocused = true
                }
                .labelStyle(.iconOnly)
                .buttonStyle(.plain)
                .help("Clear Search")
            }
        }
        .font(.title3)
        .padding(14)
    }

    private func resultButton(_ destination: MusterDestination, selected: Bool) -> some View {
        let status = attention[destination]
        return Button {
            choose(destination)
        } label: {
            HStack(spacing: 8) {
                Label(destination.title, systemImage: destination.systemImage)
                Text(destination.subtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer(minLength: 0)
                if let status {
                    Text(status.badge)
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(Color.secondary.opacity(0.2)))
                }
            }
            .frame(maxWidth: .infinity, minHeight: 28, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .listRowBackground(selected ? Color.accentColor.opacity(0.18) : Color.clear)
        .accessibilityLabel("\(destination.title), \(destination.subtitle)")
        .accessibilityValue(status?.words ?? "")
        .accessibilityAddTraits(selected ? .isSelected : [])
        .help(status?.words ?? "")
    }

    private func choose(_ destination: MusterDestination) {
        onChoose(destination)
        dismiss()
    }
}
