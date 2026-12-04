import AppKit
import SwiftUI

/// The Bearers panel:  every identity's bearer as the Worker's owner status API reported it.
///
/// It reads one file and runs nothing.  The file is the Mac poll's copy of the Worker's answer, so a
/// stopped poll, a lapsed Cloudflare Access login or a Worker that did not answer shows as not current
/// with the reason, never as healthy.
///
/// Mint, rotate and revoke run the Worker's owner action API as the owner (`BearerActions.swift`), each
/// after a confirmation.  A new bearer is shown once in a sheet and kept nowhere:  not on disk, not in a
/// log, not in the pasteboard unless the owner presses Copy.
struct BearersView: View {
    @State private var reading: BearerStatusReading?
    @ObservedObject private var actions = BearerActionGate.shared
    @State private var pending: PendingAction?
    @State private var resultLine: String?
    @State private var shownBearer: ShownBearer?

    private struct PendingAction: Identifiable {
        let action: BearerAction
        let row: BearerStatusRow
        let observedAt: Date
        var id: String { action.rawValue + row.identity }
    }

    private struct ShownBearer: Identifiable {
        let identity: String
        let bearer: String
        let expiresAt: String?
        var id: String { identity }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                header
                if let reading {
                    if let resultLine { Text(resultLine).font(.callout).textSelection(.enabled) }
                    if let problem = reading.problem { problemBox(problem) }
                    if !reading.isCurrent && reading.problem == nil {
                        problemBox("The poll's last answer is older than fifteen minutes, so these rows are not current.")
                    }
                    if !reading.alarms.isEmpty { alarms(reading.alarms) }
                    if !reading.seatTools.isEmpty || reading.seatToolsError != nil { seatTools(reading) }
                    if reading.rows.isEmpty {
                        Text("No bearer rows were read.")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    } else {
                        rows(reading)
                    }
                } else {
                    Text("Reading the bearer status\u{2026}")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 18)
        }
        .confirmationDialog(confirmTitle, isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
                            titleVisibility: .visible, presenting: pending) { item in
            Button(item.action.verb + " " + item.row.identity, role: item.action == .mint ? nil : .destructive) { run(item) }
            Button("Cancel", role: .cancel) {}
        } message: { item in
            Text(confirmMessage(item))
        }
        .sheet(item: $shownBearer) { shown in
            BearerShownSheet(shown: shown.bearer, identity: shown.identity, expiresAt: shown.expiresAt) { shownBearer = nil }
        }
        .rereadsOnTickAndWake {
            reread()
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(MusterDestination.bearers.title)
                    .font(.largeTitle.weight(.semibold))
                Spacer()
                Button {
                    reread()
                } label: {
                    Label("Read The Mac's Copy Again", systemImage: "arrow.clockwise")
                }
                .help("Reads bearer-status.json again.\u{00A0} It asks the Worker nothing.")
            }
            Text("Each identity's bearer as the Worker last reported it to the Mac's poll.  Names, kinds, times and counts only.")
                .font(.callout)
                .foregroundStyle(.secondary)
            if let generatedAt = reading?.generatedAt {
                Text("Poll answer from \(generatedAt.formatted(date: .abbreviated, time: .standard))")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func alarms(_ alarms: [BearerStatusAlarm]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Alarms In Force").font(.headline)
            ForEach(alarms) { alarm in
                Text(alarm.summary)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.red)
            }
        }
    }

    /// Every hosted seat's tools as the Worker last reported them:  missing and unavailable stand out, a known gap
    /// listed as a finding is orange and never an alarm, and nothing reads as healthy when the file is not current.
    private func seatTools(_ reading: BearerStatusReading) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Seat Tools").font(.headline)
            if let error = reading.seatToolsError {
                Text("The poll could not read the seat tools on its last run: \(error).\(reading.seatTools.isEmpty ? "" : "  The rows below are its last good view.")")
                    .font(.caption)
                    .foregroundStyle(.orange)
            }
            if !reading.findings.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Open findings (listed, not alarmed)").font(.caption.weight(.semibold))
                    ForEach(reading.findings) { finding in
                        Text("\(finding.seat): \(finding.tool) \(finding.state)")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(.orange)
                    }
                }
            }
            ForEach(reading.seatTools) { row in
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text(row.seat).font(.system(size: 12, weight: .semibold, design: .monospaced))
                        .frame(width: 100, alignment: .leading)
                    ForEach(row.tools) { tool in
                        Text(tool.tool + " " + toolWord(tool.state, current: reading.isCurrent))
                            .font(.system(size: 10, design: .monospaced))
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(toolColor(tool.state, current: reading.isCurrent).opacity(0.15))
                            .foregroundStyle(toolColor(tool.state, current: reading.isCurrent))
                    }
                    Spacer(minLength: 0)
                }
            }
        }
    }

    private func toolWord(_ state: String, current: Bool) -> String {
        current ? state.replacingOccurrences(of: "_", with: " ") : "not known"
    }

    private func toolColor(_ state: String, current: Bool) -> Color {
        guard current else { return .orange }
        switch state {
        case "ok": return .green
        case "not_applicable": return .secondary
        case "missing": return .red
        default: return .orange
        }
    }

    private func rows(_ reading: BearerStatusReading) -> some View {
        let rowsByIdentity = Dictionary(grouping: reading.rows, by: \.identity)
        var displayed = Set<String>()
        let distinctRows = reading.rows.filter { displayed.insert($0.identity).inserted }
        return VStack(alignment: .leading, spacing: 0) {
            ForEach(distinctRows) { row in
                let conflicting = rowsByIdentity[row.identity, default: []].count > 1
                let healthy = reading.canConfirmAction && !conflicting && row.isHealthy
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Image(systemName: healthy ? "checkmark.circle.fill" : "exclamationmark.circle")
                        .foregroundStyle(healthy ? Color.green : Color.orange)
                        .accessibilityHidden(true)
                    Text(row.identity).font(.system(size: 12, weight: .semibold, design: .monospaced))
                        .frame(width: 130, alignment: .leading)
                    Text(conflicting ? "conflicting records" : (reading.canConfirmAction ? row.verdict : "not known"))
                        .font(.callout)
                        .frame(width: 170, alignment: .leading)
                    if !conflicting {
                        Text(detail(row)).font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 0)
                    if !conflicting && row.hasObservedStatus {
                        actionButtons(row, reading: reading)
                    }
                }
                .padding(.vertical, 6)
                Divider()
            }
        }
    }

    private var confirmTitle: String {
        guard let pending else { return "" }
        return pending.action.verb + " the bearer for " + pending.row.identity + "?"
    }

    private func confirmMessage(_ item: PendingAction) -> String {
        switch item.action {
        case .mint: return "A new bearer is shown once.  It is not stored here."
        case .rotate: return "The live bearer stops working as soon as the new one is minted.  The seat needs the new one."
        case .revoke: return "The live bearer stops working now.  The seat is locked out until a new one is minted."
        }
    }

    /// Mint needs no live bearer and rotate and revoke need one;  the Worker refuses the rest, and a row with
    /// missing credential records cannot mint or rotate, so those buttons are off and say which records.
    @ViewBuilder
    private func actionButtons(_ row: BearerStatusRow, reading: BearerStatusReading) -> some View {
        let current = reading.canConfirmAction
        let live = row.isLive
        let waiting = actions.awaitingObservation[row.identity] != nil
        let disabled = actions.running || !current || waiting
        let change: BearerAction = live ? .rotate : .mint
        HStack(spacing: 6) {
            if waiting {
                Text("Waiting for the next poll")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Button(change.verb) { confirm(change, row: row, reading: reading) }
                .disabled(disabled || !row.allows(change))
                .help(!row.missingRecords.isEmpty
                      ? "Missing records:  " + row.missingRecords.joined(separator: ", ")
                      : (current ? "Mints a new bearer and shows it once." : "The poll's answer is not current."))
            if live {
                Button("Revoke", role: .destructive) { confirm(.revoke, row: row, reading: reading) }
                    .disabled(disabled || !row.allows(.revoke))
            }
        }
        .controlSize(.small)
    }

    private func confirm(_ action: BearerAction, row: BearerStatusRow, reading: BearerStatusReading) {
        guard let observedAt = reading.generatedAt,
              reading.matchesConfirmation(for: action, captured: row, observedAt: observedAt) else { return }
        pending = PendingAction(action: action, row: row, observedAt: observedAt)
    }

    private func reread() {
        let latest = BearerStatusReader.read()
        reading = latest
        actions.observe(latest)
    }

    private func run(_ item: PendingAction) {
        guard !actions.running, actions.awaitingObservation[item.row.identity] == nil else { return }
        reread()
        guard let reading, reading.matchesConfirmation(for: item.action, captured: item.row, observedAt: item.observedAt) else {
            resultLine = BearerActionRunner.changedReportMessage
            return
        }
        actions.running = true
        resultLine = "Running " + item.action.verb.lowercased() + " for " + item.row.identity + "…"
        Task { @MainActor in
            let request = BearerActionRequest.make(item.action, identity: item.row.identity,
                                                   mcpAccept: BearerActionRequest.mcpAccept(for: item.action, live: item.row.mcpAccept))
            var validatedAt = item.observedAt
            let outcome = await BearerActionRunner(transport: LiveBearerActionTransport()).run(request) {
                let latest = BearerStatusReader.read()
                guard let observed = latest.generatedAt,
                      latest.matchesConfirmation(for: item.action, captured: item.row, observedAt: item.observedAt) else {
                    return false
                }
                validatedAt = observed
                return true
            }
            resultLine = outcome.summary
            switch outcome {
            case .minted(let identity, let bearer, let expiresAt):
                shownBearer = ShownBearer(identity: identity, bearer: bearer, expiresAt: expiresAt)
                actions.waitForObservation(of: item.row.identity, after: max(validatedAt, Date()))
            case .revoked, .alreadyCompleted:
                actions.waitForObservation(of: item.row.identity, after: max(validatedAt, Date()))
            case .refused:
                break
            }
            reread()
            actions.running = false
        }
    }

    private func detail(_ row: BearerStatusRow) -> String {
        var parts: [String] = []
        if let kind = row.kind { parts.append(kind) }
        if let expiresAt = row.expiresAt { parts.append("expires \(expiresAt)") }
        if let accept = row.mcpAccept { parts.append(accept ? "MCP accepted" : "MCP not accepted") }
        if row.paused == true { parts.append("paused") }
        if !row.missingRecords.isEmpty { parts.append("missing records: " + row.missingRecords.joined(separator: ", ")) }
        if let count = row.mismatchCount, count > 0 { parts.append("\(count) mismatches") }
        return parts.joined(separator: " \u{00B7} ")
    }

    private func problemBox(_ text: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(.orange)
                .accessibilityHidden(true)
            Text(text)
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(.orange)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Color.orange.opacity(0.10))
    }
}

/// A new bearer, shown once.  Closing the sheet drops it;  nothing writes it anywhere.
private struct BearerShownSheet: View {
    let shown: String
    let identity: String
    let expiresAt: String?
    let done: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("New bearer for \(identity)").font(.title3.weight(.semibold))
            Text("This is the only time it is shown.  The Worker keeps a hash.  Copy it to where the seat reads it, then close this."
                 + (expiresAt.map { "  Expires \($0)." } ?? ""))
                .font(.callout)
                .foregroundStyle(.secondary)
            Text(shown)
                .font(.system(size: 11, design: .monospaced))
                .textSelection(.enabled)
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.secondary.opacity(0.12))
            HStack {
                Button("Copy") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(shown, forType: .string)
                }
                Spacer()
                Button("Close", action: done).keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 520)
    }
}
