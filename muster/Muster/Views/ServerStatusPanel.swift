import SwiftUI

/// The server status panel:  what the server's own report says.
///
/// The panel reads one file and asks nothing of the network:  the collector's report
/// at `~/.local/state/fleet-tools/server-status.json`.  It shows how Coolify is
/// working,  the busiest processes on the host,  and the watched config files whose
/// drift is not `unchanged`.
///
/// A report that cannot be trusted reads as unknown,  which is information and not a
/// fault,  so a collector that could not run shows as an unknown panel and not as a
/// broken server.
///
/// The panel never runs the collector and never writes the report.  Its buttons start an
/// action through `OpsController`,  which plans it,  shows the plan and asks Touch ID before
/// anything runs on the server. Unit controls follow their observed state, scope and permissions.
/// A Coolify application whose uuid came from a Coolify label gets Redeploy when
/// the allowlist allows redeploys (the same rule the server applies before it plans one).
///
/// The report is the one the menu reads,  held by `PlaceWatch`,  and the state at the top
/// is the menu's own words for the server,  so the panel and the menu cannot disagree.
struct ServerStatusPanel: View {
    var openServerOperator: (() -> Void)? = nil
    var openMacAgents: (() -> Void)? = nil

    @EnvironmentObject private var watch: PlaceWatch
    @EnvironmentObject private var admin: FleetAdmin
    @EnvironmentObject private var monitor: DriftMonitor
    @EnvironmentObject private var router: ServiceActionRouter
    @ObservedObject private var controller = OpsController.shared
    @State private var searchText = ""
    @State private var problemsOnly = false
    @State private var collapsedSections: Set<String> = []

    /// The allowlist in the Mac's checkout,  which decides the buttons.  It is the router's,
    /// which the menu reads too.
    private var allowlist: OpsAllowlist? { router.allowlist }

    var body: some View {
        let menu = MachineMenu(MachineMenuInputs(admin: admin, monitor: monitor, watch: watch, router: router))
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                header
                if let openServerOperator {
                    HStack {
                        Text("The Eavesdropper runs in Coolify, not as a systemd unit. Read its live status in Operator.")
                            .foregroundStyle(.secondary)
                        Button("Open Operator On The Server", action: openServerOperator)
                    }
                    .font(.callout)
                }
                stateLine(menu.serverCard)
                if let reading = watch.status {
                    pathLine(reading)
                    // The age of the Mac's copy,  in words that say it is a copy.  It is worked
                    // out at `PlaceWatch`'s own moment,  which moves every minute and on wake,
                    // so it can never disagree with the state line above.
                    ReportAgeText(origin: .serverCopiedByDoctor,
                                  freshness: ReportFreshness(
                                      generatedAt: reading.generatedAt, copiedAt: reading.copiedAt,
                                      maxAge: TimeInterval(ServerStatusContract.maxAgeSeconds), now: watch.now))
                    nextStep(menu.server.reach)
                    // The body follows the menu's reach,  the same value the state line
                    // says,  so the two never give different verdicts for one reading.
                    let mode = ServerPanelMode.make(reach: menu.server.reach, reading: reading)
                    switch mode {
                    case .reading:
                        EmptyView()
                    case .problem(let problem):
                        problemBox(problem)
                    case .lastKnown(let offersRepairs):
                        if let note = mode.lastKnownNote {
                            problemBox(note)
                        }
                        lastKnownSection(reading, offersRepairs: offersRepairs)
                    case .current:
                        if reading.hostMetrics != nil {
                            hostSection(reading)
                        }
                        serverFilterToolbar
                        if reading.hasServicesHalf {
                            servicesSection(reading)
                        }
                        if let vm = reading.botfleetVm {
                            botfleetVmSection(vm)
                        }
                        coolifySection(reading)
                        processesSection(reading)
                        configSection(reading)
                    }
                }
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 18)
        }
        // A finished action changes what the server reports,  and `PlaceWatch` reads the
        // report again after every run,  so the panel follows it with nothing of its own.
        .task {
            router.reloadAllowlist()
            watch.readNow()
        }
    }

    // MARK: The header

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(MusterDestination.serverStatus.title)
                    .font(.largeTitle.weight(.semibold))
                Spacer()
                Button {
                    router.reloadAllowlist()
                    watch.readNow()
                } label: {
                    Label("Read The Mac's Copy Again", systemImage: "arrow.clockwise")
                }
                .help("Reads the copy of the server's report the Mac holds.\u{00A0} It asks the server nothing.")
            }
            Text("What the server's own report says about the host, the units it watches, its containers, its processes, and the fleet's config files.")
                .font(.callout)
                .foregroundStyle(.secondary)
        }
    }

    /// The server's state,  in the menu's own words,  and the menu's first line about it.
    private func stateLine(_ card: PlaceCard) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            PlaceHealthLabel(health: card.health)
            if let first = card.lines.first {
                Text(first)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// What to do when the report is not current:  the next step in words,  the job that copies
    /// the report and when it next runs,  and the two actions the menu offers for the same
    /// state.  Fetch plans a restart of the doctor on this Mac,  which asks the server for its
    /// report;  Check The Server Now changes nothing and only tries the connection.
    @ViewBuilder
    private func nextStep(_ reach: ServerReach) -> some View {
        if let sentence = ServerNextStep.sentence(reach) {
            VStack(alignment: .leading, spacing: 6) {
                Text(sentence)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                if reach.offersFetch {
                    Text(DoctorSchedule.serverCopyLine(lastRunAt: watch.tools?.generatedAt, now: watch.now))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 8) {
                    if reach.offersFetch {
                        if let action = watch.macServices?.fetchAction(allowlist: allowlist, now: watch.now) {
                            Button("Fetch The Server's Report Again…") {
                                router.plan(action)
                            }
                            .disabled(router.isBusy || controller.refusesNewPlan)
                            .help("\(action.title).\(ServerStatusCopy.sentenceGap)The Fleet Tools Doctor asks the server for its report.")
                        } else if let openMacAgents {
                            Button("Open Background Agents", action: openMacAgents)
                                .help(Self.fetchUnavailable)
                        }
                    }
                    if Self.offersAsk(reach) {
                        if watch.isAsking {
                            ProgressView().controlSize(.small)
                            Text("Checking the server\u{2026}")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        } else {
                            Button("Check The Server Now") { watch.askServer() }
                                .help("Tries the read-only route to the server.\u{00A0} It changes nothing.")
                        }
                    }
                }
                if reach.offersFetch, watch.macServices?.fetchAction(allowlist: allowlist, now: watch.now) == nil {
                    Text(Self.fetchUnavailable)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                if let asked = watch.asked {
                    Text(asked.answered
                        ? "The server answered at \(FleetTime.clock(asked.at))."
                        : "The server did not answer at \(FleetTime.clock(asked.at)).")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(Color.secondary.opacity(0.08))
        }
    }

    private static let fetchUnavailable = "The current Mac agent status and permissions do not support a retry here."

    /// Check The Server Now helps only where the question is whether the server answers.
    private static func offersAsk(_ reach: ServerReach) -> Bool {
        switch reach {
        case .fetchStopped, .unreachable: return true
        default: return false
        }
    }

    /// Where the Mac keeps its copy of the report.
    private func pathLine(_ reading: ServerStatusReading) -> some View {
        Text(reading.path)
            .font(.system(size: 10, design: .monospaced))
            .foregroundStyle(.secondary)
            .textSelection(.enabled)
            .lineLimit(1)
            .truncationMode(.middle)
            .help(reading.path)
    }

    /// The last report's units,  said to be not current,  with the repairs the allowlist
    /// names when the menu offers them too.  Each one plans first and asks Touch ID before
    /// it runs on the server.
    private func lastKnownSection(_ reading: ServerStatusReading, offersRepairs: Bool) -> some View {
        // With a day word,  so a report from last night never reads as this morning's.
        let from = reading.generatedAt.map { "As of \(FreshnessWords.stamp($0, now: watch.now)), not current" } ?? ""
        let rows = ServerLastKnown.rows(reading.services, offersRepairs: offersRepairs)
        return VStack(alignment: .leading, spacing: 8) {
            sectionHeader("Last Known, Not Current", nil, from)
            if rows.isEmpty {
                Text("The last report names no units.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
            ForEach(rows) { row in
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(OpsNames.unitTitle(row.unit))
                            .font(.system(size: 12, weight: .semibold))
                        Text(row.scope.map { "\(row.unit) (\($0))" } ?? row.unit)
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 0)
                    Text(row.lastState)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(.secondary)
                    ForEach(ServerLastKnown.actions(for: row, allowlist: allowlist, offersRepairs: offersRepairs)) { choice in
                        unitActionButton(choice)
                    }
                }
                .padding(.vertical, 2)
            }
        }
    }

    /// Why the report could not be read at all.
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

    // MARK: The sections

    private var serverFilterToolbar: some View {
        let sectionIDs = ["units", "containers", "processes", "files"]
        let allCollapsed = sectionIDs.allSatisfy { collapsedSections.contains($0) }
        return HStack(spacing: 10) {
            MusterSearchField(prompt: "Filter units, containers, processes, or files\u{2026}", text: $searchText)
            Toggle("Problems Only", isOn: $problemsOnly)
                .toggleStyle(.checkbox)
                .controlSize(.small)
            Button(allCollapsed ? "Expand Sections" : "Collapse Sections") {
                if allCollapsed {
                    collapsedSections.removeAll()
                } else {
                    collapsedSections = Set(sectionIDs)
                }
            }
            .font(.caption)
            .buttonStyle(.link)
        }
    }

    private func matchesSearch(_ fields: String?...) -> Bool {
        let needle = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !needle.isEmpty else { return true }
        return fields.compactMap { $0 }.contains { $0.localizedCaseInsensitiveContains(needle) }
    }

    private func collapsibleSectionHeader(_ id: String, _ title: String, _ state: CellState?, _ detail: String) -> some View {
        let isCollapsed = collapsedSections.contains(id)
        return Button {
            if isCollapsed {
                collapsedSections.remove(id)
            } else {
                collapsedSections.insert(id)
            }
        } label: {
            HStack(spacing: 8) {
                Image(systemName: isCollapsed ? "chevron.right" : "chevron.down")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .frame(width: 10)
                    .accessibilityHidden(true)
                sectionHeader(title, state, detail)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityValue(isCollapsed ? "Collapsed" : "Expanded")
    }

    /// The title of a section,  with the state of that half of the report.
    private func sectionHeader(_ title: String, _ state: CellState?, _ detail: String) -> some View {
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

    /// A note under a section header,  in words.
    private func sectionNote(_ text: String) -> some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(.orange)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// Why a half was not read whole,  when the collector says.
    @ViewBuilder
    private func collectionNote(_ entry: ServerCollectionEntry?) -> some View {
        if let text = entry?.problemText {
            sectionNote(text)
        }
    }

    private func hostSection(_ reading: ServerStatusReading) -> some View {
        let metrics = reading.hostMetrics
        let uptime = metrics?.uptimeText.map { "up \($0)" } ?? "uptime not read"
        return VStack(alignment: .leading, spacing: 8) {
            sectionHeader("Host", reading.hostState, uptime)
            if let note = metrics?.restartNote {
                sectionNote(note)
            }
            if let note = metrics?.rebootNote {
                sectionNote(note)
            }
            if let metrics {
                if let load = metrics.loadText {
                    let cpus = metrics.cpuCount.map { " on \($0) \($0 == 1 ? "cpu" : "cpus")" } ?? ""
                    metricRow("Load", "\(load)\(cpus)", fraction: metrics.loadFraction)
                }
                if let memory = metrics.memory, let total = memory.totalBytes {
                    let available = memory.availableBytes.map { ServerStatusFormat.bytes($0) } ?? "not read"
                    metricRow(
                        "Memory",
                        "\(available) free of \(ServerStatusFormat.bytes(total))",
                        fraction: memory.usedFraction
                    )
                }
                if let swap = metrics.swap, let total = swap.totalBytes, total > 0 {
                    let free = swap.freeBytes.map { ServerStatusFormat.bytes($0) } ?? "not read"
                    metricRow(
                        "Swap",
                        "\(free) free of \(ServerStatusFormat.bytes(total))",
                        fraction: swap.usedFraction
                    )
                }
                ForEach(metrics.disks) { disk in
                    metricRow(
                        disk.mount.isEmpty ? "disk" : disk.mount,
                        diskText(disk),
                        fraction: disk.usedFraction
                    )
                }
                if metrics.loadText == nil && metrics.memory == nil && metrics.disks.isEmpty {
                    Text("The report carries no host numbers.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private func diskText(_ disk: HostDisk) -> String {
        guard let free = disk.freeBytes else { return "not read" }
        if let total = disk.totalBytes {
            return "\(ServerStatusFormat.bytes(free)) free of \(ServerStatusFormat.bytes(total))"
        }
        return "\(ServerStatusFormat.bytes(free)) free"
    }

    /// One measured number,  with a bar when there is a share to draw.
    ///
    /// The bar is amber from 85 percent and red from 95,  and a load bar is drawn against
    /// one per cpu,  so a machine that is fully busy fills it.
    private func metricRow(_ label: String, _ text: String, fraction: Double?) -> some View {
        HStack(spacing: 10) {
            Text(label)
                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                .lineLimit(1)
                .truncationMode(.middle)
                .help(label)
                .frame(width: 140, alignment: .leading)
            usageBar(fraction)
            if let fraction {
                Text(String(format: "%.0f%%", fraction * 100))
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .frame(width: 44, alignment: .trailing)
            }
            Text(text)
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .help(text)
            Spacer(minLength: 0)
        }
        .padding(.vertical, 1)
    }

    private func usageBar(_ fraction: Double?) -> some View {
        let width: CGFloat = 160
        let share = min(max(fraction ?? 0, 0), 1)
        let tint: Color = {
            guard let fraction else { return .secondary }
            if fraction >= 0.95 { return .red }
            if fraction >= 0.85 { return .orange }
            return .green
        }()
        return ZStack(alignment: .leading) {
            Capsule()
                .fill(Color.secondary.opacity(0.15))
            Capsule()
                .fill(tint)
                .frame(width: fraction == nil ? 0 : max(2, width * share))
        }
        .frame(width: width, height: 6)
        .accessibilityHidden(true)
    }

    private func servicesSection(_ reading: ServerStatusReading) -> some View {
        let failed = (reading.failedUnits ?? []).filter {
            matchesSearch($0.unit, OpsNames.menuUnitTitle($0.unit), $0.scope, $0.detailText())
        }
        let services = reading.services.filter { service in
            (!problemsOnly || service.state != .passed)
                && matchesSearch(service.unit, OpsNames.menuUnitTitle(service.unit), service.scope, service.description)
        }
        return VStack(alignment: .leading, spacing: 8) {
            collapsibleSectionHeader("units", "Fleet Units", reading.servicesState, unitsDetail(reading))
            if !collapsedSections.contains("units") {
                if allowlist == nil {
                    problemBox("Server controls require permission settings from your fleet checkout.\u{00A0} Check Fleet Checkout in Settings → Folders, then select Read The Mac's Copy Again.")
                }
                collectionNote(reading.collection?.services)
                collectionNote(reading.collection?.failedUnits)
                if failed.isEmpty && services.isEmpty {
                    Text(emptyUnitsText(reading))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(failed) { unit in
                        failedUnitRow(unit)
                    }
                    ForEach(services) { service in
                        serviceRow(service)
                    }
                }
            }
        }
    }

    private func emptyUnitsText(_ reading: ServerStatusReading) -> String {
        if !reading.services.isEmpty || reading.failedUnits?.isEmpty == false {
            return "No units match the current filters."
        }
        let coverage = [reading.collection?.services, reading.collection?.failedUnits]
        if reading.isCurrent, coverage.allSatisfy({ $0?.ok == true && $0?.isIncomplete == false }) {
            return "No units were reported."
        }
        return "Unit data is unavailable or incomplete."
    }

    /// How many units are listed and how many of them Muster can act on,  so a short list
    /// never reads as every service on the server.
    private func unitsDetail(_ reading: ServerStatusReading) -> String {
        let count = reading.services.count
        let controllable = reading.services.filter { service in
            service.scopedActions(allowlist: allowlist).contains { !$0.action.changesNothing }
        }.count
        return "\(count) \(count == 1 ? "unit" : "units"), \(controllable) can be controlled"
    }

    /// A unit systemd says has failed,  whether or not anything else names it.
    private func failedUnitRow(_ unit: ServerFailedUnit) -> some View {
        HStack(spacing: 8) {
            Text(unit.unit)
                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                .lineLimit(1)
                .truncationMode(.middle)
                .help(unit.helpText)
            Text(unit.scope ?? "system")
                .lineLimit(1)
                .fixedSize(horizontal: true, vertical: false)
                .font(.system(size: 9, design: .monospaced))
                .foregroundStyle(.secondary)
                .padding(.horizontal, 5)
                .padding(.vertical, 1)
                .background(Color.secondary.opacity(0.12), in: Capsule())
            Spacer(minLength: 0)
            Text(unit.detailText())
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(.secondary)
            FleetToolsStateBadge(state: .missing, width: 92)
        }
        .padding(.vertical, 2)
    }

    private func serviceRow(_ service: ServerService) -> some View {
        let friendly = OpsNames.menuUnitTitle(service.unit)
        return HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 6) {
                    if friendly != service.unit {
                        Text(friendly)
                            .font(.system(size: 12, weight: .semibold))
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .help(service.unit)
                    } else {
                        Text(service.unit)
                            .font(.system(size: 12, weight: .semibold, design: .monospaced))
                            .lineLimit(1)
                            .truncationMode(.middle)
                            .help(service.unit)
                    }
                    Text(service.validScope ?? "Scope Unknown")
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Color.secondary.opacity(0.12), in: Capsule())
                }
                if friendly != service.unit {
                    Text(service.unit)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                if let description = service.description, !description.isEmpty {
                    Text(description)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .help(description)
                }
                if let run = service.runText() {
                    Text(run)
                        .font(.system(size: 10))
                        .foregroundStyle(service.lastRunFailed ? Color.red : Color.secondary)
                        .lineLimit(1)
                        .help(run)
                }
            }
            Spacer(minLength: 0)
            Text(service.stateText)
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(.secondary)
            if let since = service.sinceText {
                Text("for \(since)")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            if let enabled = service.enabled {
                Text(enabled)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            ForEach(service.scopedActions(allowlist: allowlist)) { choice in
                unitActionButton(choice, stopConsequence: service.stopConsequence)
            }
            FleetToolsStateBadge(state: service.state, width: 92)
        }
        .padding(.vertical, 2)
        .contextMenu {
            Button("Copy Unit Name") { MusterClipboard.copy(service.unit) }
        }
    }

    private func unitActionButton(_ choice: ScopedServerUnitAction, stopConsequence: String? = nil) -> some View {
        let title: String
        let detail: String
        if case .serverUnit(let verb, _) = choice.action {
            title = verb.title
            detail = (verb == .stop ? stopConsequence : nil) ?? choice.action.title
        } else {
            title = "Logs"
            detail = "Plan reading this unit's last journal lines."
        }
        return Button(title) {
            guard !controller.refusesNewPlan else { return }
            controller.plan(choice.action, expectedServerUnitScope: choice.scope)
        }
        .controlSize(.small)
        .disabled(controller.refusesNewPlan)
        .accessibilityLabel("\(choice.action.title) (\(choice.scope) scope)")
        .help("\(detail) (\(choice.scope) scope)")
    }

    private func botfleetVmSection(_ vm: BotFleetVmStatus) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionHeader("BotFleet Local VM", vm.state, vm.containerName ?? vm.target)
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(vm.statusText)
                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    HStack(spacing: 8) {
                        if let runtime = vm.runtime, !runtime.isEmpty {
                            Text("Runtime: \(runtime)")
                        }
                        if let state = vm.containerState, !state.isEmpty {
                            Text("Container: \(state)")
                        }
                        if let desktopReady = vm.desktopReady {
                            Text("Desktop: \(desktopReady ? "ready" : "not ready")")
                        }
                        if let mode = vm.mode, !mode.isEmpty {
                            Text("Mode: \(mode)")
                        }
                    }
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                }
                Spacer(minLength: 8)
                ForEach(OpsVerb.allCases, id: \.self) { verb in
                    if vm.offers(verb, allowlist: allowlist) {
                        Button("\(verb.title)…") {
                            router.plan(.serverBotFleetVm(verb: verb, target: vm.target))
                        }
                        .disabled(router.isBusy || controller.refusesNewPlan)
                    }
                }
            }
            .padding(10)
            .background(Color.secondary.opacity(0.06), in: RoundedRectangle(cornerRadius: 6))
        }
    }

    private func coolifySection(_ reading: ServerStatusReading) -> some View {
        let containers = reading.coolifyProblemsFirst.filter { resource in
            (!problemsOnly || resource.resourceStatus != .running
                || (resource.restartCount ?? 0) > 0 || resource.oomKilled == true)
                && matchesSearch(resource.name, resource.container)
        }
        return VStack(alignment: .leading, spacing: 8) {
            collapsibleSectionHeader("containers", "Containers", reading.coolifyState, containersDetail(reading))
            if !collapsedSections.contains("containers") {
                collectionNote(reading.collection?.coolify)
                if reading.coolify.isEmpty {
                    Text("The report names no containers.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else if containers.isEmpty {
                    Text("No containers match the current filter.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(containers) { resource in
                        coolifyRow(resource, reading: reading)
                    }
                }
            }
        }
    }

    /// How many containers the report lists and how many of them are running.
    private func containersDetail(_ reading: ServerStatusReading) -> String {
        let count = reading.coolify.count
        let running = reading.coolify.filter { $0.resourceStatus == .running }.count
        return "\(count) \(count == 1 ? "container" : "containers"), \(running) running"
    }

    private func coolifyRow(_ resource: CoolifyResource, reading: ServerStatusReading) -> some View {
        let offersRedeploy = reading.offersRedeploy(resource)
        return HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text(resource.name.isEmpty ? "unnamed" : resource.name)
                    .font(.system(size: 12, weight: .semibold, design: .monospaced))
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .help(resource.container ?? resource.name)
                HStack(spacing: 6) {
                    Text(resource.resourceType.rawValue)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Color.secondary.opacity(0.12), in: Capsule())
                    if let image = resource.image, !image.isEmpty {
                        Text(image)
                            .font(.system(size: 9, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                            .help(image)
                    }
                }
                if let signal = resource.signalText() {
                    Text(signal)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .help(signal)
                }
                if !offersRedeploy, let blocked = resource.redeployBlockedText {
                    Text(blocked)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .help(blocked)
                }
            }
            Spacer(minLength: 0)
            if let cpu = resource.cpuText {
                Text("cpu \(cpu)")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            if let memory = resource.memoryText {
                Text("mem \(memory)")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            if let updated = resource.updatedLabel {
                Text(updated)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            // Only an application whose uuid came from a Coolify label is offered:  the
            // server refuses every other row,  so a button there would only lead to a
            // refused plan.
            if allowlist?.coolifyRedeploy == true, offersRedeploy {
                let scope = RedeployScope.make(reading: reading, resource: resource)
                Button("Redeploy") {
                    // The plan says the whole application restarts,  not only this row.
                    RedeployScopeNotes.shared.note(scope, uuid: resource.uuid)
                    controller.plan(.coolifyRedeploy(
                        uuid: resource.uuid,
                        name: reading.redeployName(of: resource)
                    ))
                }
                .controlSize(.small)
                .disabled(controller.refusesNewPlan)
                .help("Plan a redeploy of this application on the server.\(ServerStatusCopy.sentenceGap)\(scope.sentence)")
            }
            FleetToolsStateBadge(state: resource.state, width: 92)
        }
        .padding(.vertical, 2)
    }

    private func processesSection(_ reading: ServerStatusReading) -> some View {
        let processes = reading.processes.filter {
            matchesSearch($0.displayName, $0.owner, $0.belongsTo, "\($0.pid)")
        }
        return VStack(alignment: .leading, spacing: 8) {
            // No badge:  a list of busy processes checks nothing,  so it cannot pass.
            collapsibleSectionHeader("processes", "Top Processes", nil, processesDetail(reading))
            if !collapsedSections.contains("processes") {
                collectionNote(reading.collection?.processes)
                if problemsOnly {
                    Text("Top busy processes are not health-checked.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                if reading.processes.isEmpty {
                    Text("The report names no processes.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else if processes.isEmpty {
                    Text("No processes match the current filter.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(processes) { process in
                        processRow(process)
                    }
                }
            }
        }
    }

    /// How many processes are listed,  and how long their cpu was measured over.
    private func processesDetail(_ reading: ServerStatusReading) -> String {
        let count = "\(reading.processes.count) \(reading.processes.count == 1 ? "process" : "processes")"
        guard let seconds = reading.processSampleSeconds else { return count }
        return "\(count), measured over \(String(format: "%g", seconds))s"
    }

    private func processRow(_ process: ServerProcess) -> some View {
        HStack(spacing: 8) {
            Text("\(process.pid)")
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(.secondary)
                .frame(width: 70, alignment: .leading)
            Text(process.displayName)
                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                .lineLimit(1)
                .truncationMode(.middle)
                .help(process.displayName)
            Text(process.owner ?? "unknown")
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(.secondary)
            if let home = process.belongsTo {
                Text(home)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .help(home)
            }
            Spacer(minLength: 0)
            if let cpu = process.coresText {
                Text("cpu \(cpu)")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            if let memory = process.memoryText {
                Text("mem \(memory)")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 2)
    }

    private func configSection(_ reading: ServerStatusReading) -> some View {
        let drifted = reading.driftedFiles.filter { matchesSearch($0.fileName, $0.path) }
        let noticed: [WatchedFile] = problemsOnly ? [] : reading.noticedFiles.filter { matchesSearch($0.fileName, $0.path) }
        let removedCheckouts: [ServerRemovedCheckout] = problemsOnly ? [] : reading.removedCheckouts.filter { matchesSearch($0.text) }
        return VStack(alignment: .leading, spacing: 8) {
            collapsibleSectionHeader(
                "files",
                "Changed Since The Last Report",
                reading.configState,
                "\(reading.driftedFiles.count) of \(reading.files.count) \(reading.files.count == 1 ? "file" : "files") changed"
            )
            if !collapsedSections.contains("files") {
                // What "changed" is measured against,  so it never reads as drift from what the
                // checkout should hold.
                Text(ServerConfigCopy.comparisonNote)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if reading.filesTruncated {
                    sectionNote(partialListText(reading.filesSummary))
                } else {
                    collectionNote(reading.collection?.files)
                }
                ForEach(removedCheckouts) { checkout in
                    Text(checkout.text)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if reading.files.isEmpty {
                    Text("The report watches no files.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else if problemsOnly && reading.driftedFiles.isEmpty {
                    Text(reading.noticedFiles.isEmpty
                        ? "No watched file changed since the last report."
                        : "No drifted watched files (informational changes hidden by Problems Only).")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else if reading.driftedFiles.isEmpty {
                    Text(reading.noticedFiles.isEmpty
                        ? "No watched file changed since the last report."
                        : "Only files kept for information changed since the last report.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else if drifted.isEmpty && noticed.isEmpty {
                    Text("No files match the current filter.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(drifted) { file in
                        fileRow(file)
                    }
                }
                if !noticed.isEmpty {
                    Text("Changed, for information only")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                        .padding(.top, 4)
                    ForEach(noticed) { file in
                        fileRow(file)
                    }
                }
            }
        }
    }

    /// The note for a file list the collector cut short.
    private func partialListText(_ summary: ServerFilesSummary?) -> String {
        let cut = summary?.cutCheckouts ?? []
        let ending = cut.isEmpty
            ? ""
            : "\(ServerStatusCopy.sentenceGap)Cut short: \(cut.joined(separator: ", "))."
        if let found = summary?.found, let limit = summary?.limit {
            return "Partial list: the collector found \(found) files and read \(limit).\(ending)"
        }
        return "Partial list: the collector stopped at its limit.\(ending)"
    }

    private func fileRow(_ file: WatchedFile) -> some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text(file.fileName)
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                Text(file.path)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .help(file.path)
            }
            Spacer(minLength: 0)
            if let when = file.whenText() {
                Text(when)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            if let size = file.sizeText {
                Text(size)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            Text(file.fileDrift.rawValue)
                .font(.system(size: 10, weight: .medium, design: .monospaced))
                .foregroundStyle(tint(for: file.state))
        }
        .padding(.vertical, 2)
    }

    /// The colour a row's state carries,  from the app's own palette.
    private func tint(for state: CellState) -> Color {
        switch state {
        case .missing: return .red
        case .drift: return .orange
        case .unproven, .unknown: return .indigo
        case .passed: return .green
        case .unsupported: return .secondary
        case .covered: return .secondary
        }
    }
}
