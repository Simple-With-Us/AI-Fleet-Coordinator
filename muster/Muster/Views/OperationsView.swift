import SwiftUI

/// The three panels that were Operations:  the Mac's background agents,  the server's
/// updates,  and the history of actions run from the Mac.
///
/// Operations held all three on one page under the Server heading,  so the Mac's agents
/// could be stopped from under a heading that said Server.  Each part is now its own panel
/// under the place it acts on,  and they share one read:  the saved Mac report,  the
/// allowlist and the audit log.  Reading the Mac's agents collects current agents through
/// the existing read-only collector without writing a report.  Changes use `OpsController`:
/// plan,  review,  Touch ID,  re-plan,  then run.
struct OperationsView: View {
    /// Which of the three panels this is.
    enum Part {
        case agents
        case updates
        case history

        /// The panel's place in the sidebar,  which names it.
        var destination: MusterDestination {
            switch self {
            case .agents: return .macAgents
            case .updates: return .serverUpdates
            case .history: return .actionHistory
            }
        }
    }

    let part: Part

    /// What the menu knows about reaching the server,  so an update is not offered as if it
    /// could run when the Mac already knows the server cannot be reached.
    @EnvironmentObject private var watch: PlaceWatch
    @EnvironmentObject private var router: ServiceActionRouter
    /// The agents shown:  the newest good reading of the saved file or of a live collection.
    @State private var agents = MacAgentsShown()
    @State private var agentFilter: MacAgentFilter = .all
    @State private var agentSearch = ""
    /// When the saved file was last read,  and when the Mac last woke.
    @State private var readAt: Date?
    @State private var wokeAt: Date?
    @State private var allowlist: OpsAllowlist?
    @State private var allowlistPath = ""
    @State private var audit: OpsAuditReading?
    @State private var auditSearch = ""
    @State private var auditHostFilter: OpsAuditHostFilter = .all
    @State private var auditResultFilter: OpsAuditResultFilter = .all
    @State private var auditExpanded = false
    @State private var loading = false
    @State private var collectingAgents = false
    @State private var refreshRequests = OperationsRefreshRequests()
    @ObservedObject private var controller = OpsController.shared

    init(part: Part) {
        self.part = part
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                header
                switch part {
                case .agents:
                    HogHunterMacPanel()
                    if loading && agents.reading == nil {
                        Text("Reading the Mac's agents\u{2026}")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    } else {
                        TimelineView(.periodic(from: .now, by: ReportFreshness.tickInterval)) { context in
                            agentsSection(agents, now: context.date)
                        }
                    }
                case .updates:
                    if loading && allowlist == nil {
                        Text("Reading the allowlist\u{2026}")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    } else {
                        updatesSection
                    }
                case .history:
                    if loading && audit == nil {
                        Text("Reading the action log\u{2026}")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    } else {
                        auditSection
                    }
                }
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 18)
        }
        // The saved file,  the allowlist and the log are read again every minute and when the
        // Mac wakes,  so a newer file never sits unread beside older rows.
        .rereadsOnTickAndWake(onWake: { wokeAt = Date() }) {
            await load(collectAgents: false)
        }
        .onChange(of: controller.completedRuns) { _, _ in
            let localAgentChanged: Bool
            if part == .agents, let action = controller.phase.action, case .macAgent = action {
                localAgentChanged = true
            } else {
                localAgentChanged = false
            }
            Task { await load(collectAgents: localAgentChanged) }
        }
    }

    // MARK: The header

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(part.destination.title)
                    .font(.largeTitle.weight(.semibold))
                Spacer()
                Button {
                    Task { await load(collectAgents: part == .agents) }
                } label: {
                    Label(refreshTitle, systemImage: "arrow.clockwise")
                }
                .disabled(loading || collectingAgents || controller.isBusy)
                .help(refreshHelp)
            }
            Text(description)
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if loading || collectingAgents {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.small)
                    Text(collectingAgents ? "Reading the Mac's agents\u{2026}" : "Reading\u{2026}")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            if controller.isBusy {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.small)
                    Text(controller.phase.action?.title ?? "An action is running.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    /// The panel's one reread,  named for what it reads.
    private var refreshTitle: String {
        switch part {
        case .agents: return "Read The Mac's Agents"
        case .updates: return "Read The Allowlist Again"
        case .history: return "Read The Log Again"
        }
    }

    private var refreshHelp: String {
        switch part {
        case .agents: return "Checks the Mac's current agents without changing them."
        case .updates: return "Reads the allowlist in the Mac's checkout again."
        case .history: return "Reads the Mac's action log again."
        }
    }

    private var description: String {
        let gap = ServerStatusCopy.sentenceGap
        switch part {
        case .agents:
            return "The LaunchAgents the Mac runs for the fleet, and Hog Hunter's report about the Mac.\(gap)A change shows its plan and asks Touch ID before it runs on the Mac."
        case .updates:
            return "The updates the allowlist names.\(gap)An update shows its plan and asks Touch ID before it runs on the server."
        case .history:
            return "What was run from the Mac, newest first, and the machine each action ran on."
        }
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

    private func sectionHeader(_ title: String, state: CellState?, detail: String) -> some View {
        HStack(spacing: 10) {
            Text(title)
                .font(.headline)
            if let state {
                FleetToolsStateBadge(state: state, width: 92)
            }
            Spacer()
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    // MARK: The Mac's agents

    /// The agents at a moment.  Their age and verdict are worked out again for `now`,  so the
    /// rows go stale on screen when their reading does.
    @ViewBuilder
    private func agentsSection(_ shown: MacAgentsShown, now: Date) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if let raw = shown.reading {
                // A live collection is read when it lands,  so only the saved file's read can
                // be from before a sleep.
                let freshness = raw.freshness(now: now,
                                              readAt: shown.source == .savedFile ? readAt : nil,
                                              wokeAt: shown.source == .savedFile ? wokeAt : nil)
                let services = raw.aged(by: freshness)
                let current = services.problem == nil && services.isCurrent
                let origin: ReportOrigin = shown.source == .collectedLive
                    ? .collectedNow : .macCollector("the Mac services collector")
                sectionHeader(
                    "LaunchAgents",
                    state: current ? services.state : nil,
                    detail: services.problem == nil
                        ? "\(services.loadedCount) loaded · \(services.agents.count) reported"
                            + (services.unreadCount > 0 ? ", \(services.unreadCount) unread" : "")
                        : ""
                )
                if let line = ReportFreshnessCopy.ageLine(origin, freshness) {
                    Text(line)
                        .font(.caption)
                        .foregroundStyle(services.isCurrent ? Color.secondary : Color.orange)
                }
                if shown.source == .savedFile {
                    Text(services.path)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                if let failed = shown.collectProblem {
                    problemBox("The last collection failed, so the rows below are from before it.\u{00A0} \(failed)")
                }
                if let problem = services.problem {
                    problemBox(problem)
                } else if freshness.verdict == .checking {
                    Text("Reading the saved file again, because the Mac woke since it was read\u{2026}")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else if !services.isCurrent {
                    problemBox("These rows are past their \(FreshnessWords.window(TimeInterval(MacServicesContract.maxAgeSeconds))) window, so they are old evidence, not current health.\u{00A0} Choose \(refreshTitle) to collect current state.")
                    // The last rows stay in view,  dimmed and without actions,  so the owner
                    // can see what they said without taking them for current health.
                    if !services.agents.isEmpty {
                        VStack(alignment: .leading, spacing: 2) {
                            GridRowHeader(labels: ["Agent", "Installed", "Last Known State"])
                            ForEach(services.agents) { agent in
                                agentRow(agent, actions: nil)
                            }
                        }
                        .opacity(0.55)
                        .disabled(true)
                    }
                } else if services.agents.isEmpty {
                    Text("The file names no agents.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    if allowlist == nil {
                        problemBox("Agent controls require permission settings from your fleet checkout.\u{00A0} Check Fleet Checkout in Settings → Folders.")
                    }
                    currentAgentRows(services.agents, allowlist: shown.collectProblem == nil ? allowlist : nil)
                }
            } else {
                sectionHeader("LaunchAgents", state: nil, detail: "")
                Text("No file yet.\u{00A0} Choose \(refreshTitle) to collect it.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
        }
    }

    func currentAgentRows(_ agents: [MacAgent], allowlist: OpsAllowlist? = nil) -> some View {
        let rows = agentFilter.rows(in: agents, search: agentSearch)
        let trimmedSearch = agentSearch.trimmingCharacters(in: .whitespacesAndNewlines)
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 12) {
                Picker("Show", selection: $agentFilter) {
                    ForEach(MacAgentFilter.allCases) { filter in
                        Text(filter.rawValue).tag(filter)
                    }
                }
                .pickerStyle(.menu)
                .fixedSize()
                MusterSearchField(prompt: "Filter agents\u{2026}", text: $agentSearch)
                    .frame(maxWidth: 260)
                Text((agentFilter == .all && trimmedSearch.isEmpty) ? "\(rows.count) agents" : "\(rows.count) of \(agents.count) agents")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            .padding(.bottom, 4)
            if rows.isEmpty {
                if !trimmedSearch.isEmpty {
                    HStack(spacing: 8) {
                        Text("No agents match \"\(trimmedSearch)\".")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                        Button("Reset Filters") {
                            agentFilter = .all
                            agentSearch = ""
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                } else {
                    Text(agentFilter == .review ? "No agents need review." : "No uninstalled agents in this report.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            } else {
                let showsActions = allowlist != nil
                GridRowHeader(labels: showsActions ? ["Agent", "Installed", "State", "Actions"] : ["Agent", "Installed", "State"])
                ForEach(rows) { agent in
                    agentRow(agent, actions: showsActions ? agent.actionAvailability(allowlist: allowlist) : nil)
                }
            }
        }
    }

    private func agentRow(_ agent: MacAgent, actions: MacAgentActions?) -> some View {
        let friendly = OpsNames.menuAgentTitle(agent.label)
        return HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 1) {
                if friendly != agent.label {
                    Text(friendly)
                        .font(.system(size: 11, weight: .semibold))
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .help(agent.label)
                    Text(agent.label)
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                } else {
                    Text(agent.label)
                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                Text(agent.plistInRepo ? "plist in the repository" : "named by the allowlist")
                    .font(.system(size: 9))
                    .foregroundStyle(.secondary)
            }
            .contextMenu {
                Button("Copy Agent Label") { MusterClipboard.copy(agent.label) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Text(agent.isObserved ? (agent.installed ? "yes" : "no") : "—")
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .leading, spacing: 2) {
                Label {
                    Text(agent.statusText)
                        .font(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                } icon: {
                    Image(systemName: agent.needsReview ? "exclamationmark.circle.fill" : "circle.fill")
                        .font(.caption2)
                        .foregroundStyle(agent.state.tint)
                        .accessibilityHidden(true)
                }
                if let previousExit = agent.previousExitText {
                    Text(previousExit)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if let actions {
                HStack(spacing: 4) {
                    let verbs = actions.verbs
                    ForEach(verbs, id: \.self) { verb in
                        let action = OpsAction.macAgent(verb: verb, label: agent.label)
                        let title = agent.buttonTitle(for: verb)
                        let spoken = "\(title) \(agent.label) On The Mac"
                        Button("\(title)\u{2026}") {
                            router.plan(action)
                        }
                        .controlSize(.small)
                        .disabled(controller.refusesNewPlan || collectingAgents)
                        .help(spoken)
                        .accessibilityLabel(spoken)
                    }
                    if actions == .needsProcessCheck {
                        Text("Read the agents again to verify this process.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else if verbs.isEmpty {
                        Spacer(minLength: 0)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(.vertical, 2)
    }

    // MARK: The server's updates

    /// Whether an update can run,  from the same reach the menu and Server Status read.
    private var serverGate: ServerActionGate {
        ServerActionGate.make(reach: ServerReach.make(status: watch.status, tools: watch.tools),
                              asked: watch.asked)
    }

    private var updatesSection: some View {
        let gate = serverGate
        let current: Bool
        if case .current = ServerReach.make(status: watch.status, tools: watch.tools) {
            current = true
        } else {
            current = false
        }
        return VStack(alignment: .leading, spacing: 8) {
            sectionHeader(
                "Updates",
                state: nil,
                detail: allowlist.map { "\($0.updates.count) \($0.updates.count == 1 ? "updater" : "updaters")" } ?? ""
            )
            if let allowlist, !allowlist.updates.isEmpty {
                Text("These rows are the server\u{2019}s updaters, not updates waiting to run: a row stays after its update runs. The line under a row says when it last ran and how it ended.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let note = gate.note {
                HStack(alignment: .top, spacing: 10) {
                    Text(note)
                        .font(.callout)
                        .foregroundStyle(gate.blocked ? Color.orange : Color.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    if gate.blocked {
                        if watch.isAsking {
                            ProgressView().controlSize(.small)
                        } else {
                            Button("Check The Server Now") { watch.askServer() }
                                .help("Tries the read-only route to the server.\u{00A0} It changes nothing.")
                        }
                    }
                }
            }
            if let allowlist {
                if allowlist.updates.isEmpty {
                    Text("The allowlist names no updates.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(allowlist.updates) { update in
                        let service = updateService(update)
                        let running = current && service.map(updateIsRunning) == true
                        let pending = update.name == "fleet-cli" && controller.hasPendingFleetCLIUpdate
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 10) {
                                Text(update.name)
                                    .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                Text("\(update.unit) (\(update.scope))")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                                Spacer(minLength: 0)
                                let action = OpsAction.serverUpdate(name: update.name)
                                let spoken = action.title
                                Button("Run Update\u{2026}") {
                                    controller.plan(action)
                                }
                                .controlSize(.small)
                                .disabled(controller.refusesNewPlan || gate.blocked || running || pending)
                                .help(running ? "The server already reports this update running." : (gate.note ?? spoken))
                                .accessibilityLabel(spoken)
                                if pending {
                                    Button(controller.isRechecking ? "Checking Receipt\u{2026}" : "Recheck Update") {
                                        controller.recheckSubmittedUpdate()
                                    }
                                    .controlSize(.small)
                                    .disabled(!controller.canRecheckUpdate)
                                    .help("Reads the receipt for the update already submitted.")
                                }
                            }
                            if let run = updateRunState(update) {
                                Text(run.text)
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundStyle(run.failed ? Color.red : Color.accentColor)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            if let status = updateStatus(update, service: service, current: current) {
                                Text(status.text)
                                    .font(.system(size: 10))
                                    .foregroundStyle(status.failed ? Color.red : Color.secondary)
                                    .lineLimit(1)
                                    .help(status.text)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                }
            } else {
                problemBox("The allowlist could not be read at \(allowlistPath), so no update is offered.")
            }
        }
    }

    /// The live word for this update while this Mac plans or runs it,  and right after:
    /// the sheet's own stage sentence during the run,  then the result's title and advice.
    /// Nil when the controller's one plan is for something else or nothing is in flight.
    private func updateRunState(_ update: OpsAllowlist.Update) -> (text: String, failed: Bool)? {
        let action = OpsAction.serverUpdate(name: update.name)
        switch controller.phase {
        case .planning(let shown) where shown == action:
            return ("Reading its plan\u{2026}", false)
        case .review(let shown, _) where shown == action:
            return ("Its plan is open for review.", false)
        case .running(let shown, _) where shown == action:
            if let stage = controller.runStage {
                let elapsed = controller.stageStartedAt.map { Date().timeIntervalSince($0) } ?? 0
                return (stage.sentence(for: action, elapsed: elapsed), false)
            }
            return ("Running\u{2026}", false)
        case .finished(let shown, let outcome) where shown == action:
            let advice = outcome.advice(for: action).map { ServerStatusCopy.sentenceGap + $0 } ?? ""
            return (outcome.resultTitle(for: action) + advice,
                    outcome.kind == .failed || outcome.kind == .refused)
        case .failed(let shown, let problem) where shown == action:
            return (problem, true)
        default:
            guard update.name == "fleet-cli", let outcome = controller.latestFleetCLIUpdateOutcome else { return nil }
            let advice = outcome.advice(for: action).map { ServerStatusCopy.sentenceGap + $0 } ?? ""
            return (outcome.resultTitle(for: action) + advice,
                    outcome.kind == .failed || outcome.kind == .refused)
        }
    }

    private func updateService(_ update: OpsAllowlist.Update) -> ServerService? {
        let services = watch.status?.services.filter { $0.validScope == update.scope } ?? []
        return services.first { $0.job == update.unit } ?? services.first { $0.unit == update.unit }
    }

    private func updateIsRunning(_ service: ServerService) -> Bool {
        service.jobRunning || (!service.unit.hasSuffix(".timer")
            && (service.subState == "running" || service.activeState == "activating"))
    }

    /// The read-only status under an update's row:  the last run of its unit,  from the
    /// status report's own timer row,  and how far the component trails its upstream
    /// when the collector counted it.  Nil when the report says nothing about either.
    private func updateStatus(_ update: OpsAllowlist.Update, service: ServerService?, current: Bool) -> (text: String, failed: Bool)? {
        var parts: [String] = []
        var failed = false
        if let service {
            if !current && updateIsRunning(service) {
                parts.append("The job was running.")
            } else if let run = service.runText() {
                parts.append(run)
                failed = current && service.lastRunFailed
            }
        }
        if let row = watch.status?.updates.first(where: { $0.name == update.name }),
           let behind = row.commitsBehind {
            let upstream = row.upstream ?? "upstream"
            parts.append(behind == 0 ? "Up to date with \(upstream)." : "\(behind) behind \(upstream).")
        }
        guard !parts.isEmpty else { return nil }
        let age: String
        if let at = watch.status?.generatedAt {
            age = "\(current ? "Reported" : "Last known") at \(FleetTime.clock(at))."
        } else {
            age = "Report time unavailable."
        }
        return (([age] + parts).joined(separator: ServerStatusCopy.sentenceGap), failed)
    }

    // MARK: The action history

    private var auditSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionHeader("Actions", state: nil, detail: "Newest first")
            if let audit {
                if let problem = audit.problem {
                    problemBox(problem)
                } else if audit.entries.isEmpty {
                    Text("No recent actions were recorded.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    let matches = audit.filteredEntries(
                        host: auditHostFilter,
                        result: auditResultFilter,
                        search: auditSearch
                    )
                    let visible = auditExpanded ? matches : Array(matches.prefix(OpsAuditLog.defaultLimit))
                    auditToolbar(shown: visible.count, matches: matches.count, total: audit.totalParsed)
                    if visible.isEmpty {
                        HStack(spacing: 8) {
                            Text("No actions match the current filter.")
                                .font(.callout)
                                .foregroundStyle(.secondary)
                            Button("Reset Filters") {
                                auditSearch = ""
                                auditHostFilter = .all
                                auditResultFilter = .all
                            }
                            .buttonStyle(.link)
                        }
                    } else {
                        GridRowHeader(labels: ["Time", "Machine", "Verb", "Target", "Result"])
                        LazyVStack(alignment: .leading, spacing: 0) {
                            ForEach(visible) { entry in
                                auditRow(entry)
                            }
                        }
                    }
                    if !auditExpanded && matches.count > visible.count {
                        Button("Show \(matches.count - visible.count) More Matching Actions") {
                            auditExpanded = true
                        }
                        .font(.caption.weight(.medium))
                        .buttonStyle(.link)
                    } else if auditExpanded && matches.count > OpsAuditLog.defaultLimit {
                        Button("Show First \(OpsAuditLog.defaultLimit) Rows") {
                            auditExpanded = false
                        }
                        .font(.caption.weight(.medium))
                        .buttonStyle(.link)
                    }
                }
                if audit.unreadable > 0 {
                    Text("\(audit.unreadable) line(s) of the log could not be read.")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
                Text(audit.path)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
        }
    }

    private func auditToolbar(shown: Int, matches: Int, total: Int) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                MusterSearchField(prompt: "Filter verb, target, machine, or result\u{2026}", text: $auditSearch)
                Picker("Machine", selection: $auditHostFilter) {
                    ForEach(OpsAuditHostFilter.allCases) { option in
                        Text(option.label).tag(option)
                    }
                }
                .pickerStyle(.menu)
                Picker("Result", selection: $auditResultFilter) {
                    ForEach(OpsAuditResultFilter.allCases) { option in
                        Text(option.label).tag(option)
                    }
                }
                .pickerStyle(.menu)
            }
            let summary = matches == total ? "\(shown) of \(total) recent actions" : "\(shown) shown · \(matches) matches in \(total) recent actions"
            Text(summary)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private func auditRow(_ entry: OpsAuditEntry) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 0) {
                GridCellText(value: entry.clockText)
                if let date = entry.date {
                    Text(FleetTime.ageText(since: date) + " ago")
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            GridCellText(value: ActionHistoryWords.host(entry.host, via: entry.via))
                .frame(maxWidth: .infinity, alignment: .leading)
            GridCellText(value: entry.verb ?? "\u{2014}")
                .frame(maxWidth: .infinity, alignment: .leading)
            GridCellText(value: entry.target ?? "\u{2014}", emphasised: true)
                .lineLimit(1)
                .truncationMode(.middle)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(entry.result ?? "unknown")
                .font(.system(size: 11, weight: .medium, design: .monospaced))
                .foregroundStyle(entry.state.tint)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.vertical, 1)
        .contextMenu {
            Button("Copy Row Summary") {
                MusterClipboard.copy(
                    "\(entry.clockText) [\(entry.host ?? "-")] \(entry.verb ?? "-") \(entry.target ?? "-") -> \(entry.result ?? "unknown")"
                )
            }
            if let target = entry.target, !target.isEmpty {
                Button("Copy Target") {
                    MusterClipboard.copy(target)
                }
            }
        }
    }

    // MARK: The read

    /// Read local operations data and, when requested, obtain a fresh agent snapshot.
    private func load(collectAgents: Bool = true) async {
        refreshRequests.request(collectAgents: collectAgents)
        await drainPendingRefreshes()
    }

    private func drainPendingRefreshes() async {
        guard !loading else { return }
        if refreshRequests.metadataRequested {
            loading = true
            defer { loading = false }
            var metadataPasses = 0
            repeat {
                refreshRequests.beginMetadataRead()
                metadataPasses += 1
                let servicesURL = MacServicesReportReader.reportURL()
                let allowlistURL = OpsAllowlist.url(repoRoot: FleetConfigLocation.resolve().repoRoot)
                let auditURL = OpsAuditLog.logURL()
                // Stamped with the time the read started,  so bytes read before a sleep are never
                // stamped after the wake.  A wake mid-read queues its own pass through
                // refreshRequests,  so the loop reads again.
                let started = Date()
                let shouldReadAudit = part == .history
                let (readServices, readAllowlist, readAudit) = await Task.detached(priority: .userInitiated) {
                    (
                        MacServicesReportReader.read(at: servicesURL),
                        OpsAllowlist.read(at: allowlistURL),
                        shouldReadAudit ? OpsAuditLog.read(at: auditURL, limit: OpsAuditLog.expandedLimit) : nil
                    )
                }.value
                // A newer saved file replaces older rows,  and a file that could not be read
                // never replaces good ones.
                // Only a read that the rows now come from counts as read after a wake:  a file
                // that was discarded leaves the rows checking.
                if agents.takeSaved(readServices) {
                    readAt = started
                }
                allowlist = readAllowlist
                allowlistPath = allowlistURL.path
                audit = readAudit
            } while refreshRequests.shouldRepeatMetadataRead(completedPasses: metadataPasses)
        }
        if refreshRequests.agentsRequested && !collectingAgents {
            collectingAgents = true
            defer { collectingAgents = false }
            repeat {
                refreshRequests.beginAgentRead()
                schedulePendingMetadataRead()
                // A failed collection keeps the last good rows and says why beside them.
                let collected = await MacServicesCollector(repoRoot: FleetConfigLocation.resolve().repoRoot).collect()
                agents.takeCollected(collected)
            } while refreshRequests.agentsRequested
        }
        schedulePendingMetadataRead()
    }

    private func schedulePendingMetadataRead() {
        guard refreshRequests.scheduleMetadataDrainIfNeeded() else { return }
        Task {
            refreshRequests.beginScheduledMetadataDrain()
            await drainPendingRefreshes()
        }
    }
}

#Preview {
    OperationsView(part: .agents)
        .environmentObject(PlaceWatch(interval: nil))
}
