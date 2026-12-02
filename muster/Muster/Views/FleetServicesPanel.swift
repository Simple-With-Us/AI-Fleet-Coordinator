import SwiftUI

/// The Services panel:  every long-lived process the fleet runs on the Mac,  and what the
/// owner can do about each one.
///
/// The panel is the wide version of the menu's The Mac section:  the same services,  the
/// same states and the same actions on the same route,  with room for BotFleet Server's
/// own controls and for the reason a service cannot be changed.
///
/// The states are probed and never assumed:  a pm2 application is what pm2 reports,  a
/// launchd agent is what launchctl reports,  and the BotFleet MCP Server is what its
/// own health endpoint reports.
struct FleetServicesPanel: View {
    var openServerOperator: (() -> Void)? = nil

    @EnvironmentObject private var admin: FleetAdmin
    @EnvironmentObject private var router: ServiceActionRouter
    @StateObject private var processModel = FleetProcessModel()
    @AppStorage(MusterSettings.keepServicesRunningDefaultsKey) private var keepServicesRunning = true

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                header
                if let openServerOperator {
                    HStack {
                        Text("The Mac listener is retired. The active Eavesdropper runs on the server.")
                            .foregroundStyle(.secondary)
                        Button("Open Operator On The Server", action: openServerOperator)
                    }
                    .font(.callout)
                }
                serverCard
                musterCard
                reconcilerLine
                if let problem = admin.ownerStopProblem {
                    problemBox(problem, heading: "Muster Cannot Keep Your Stops")
                }
                if let problem = lastProblem {
                    problemBox(problem, heading: FleetActionWords.panelHeading(actionState: router.actionState,
                                                                               adminProblem: admin.problem,
                                                                               adminProblemIsNotKnown: admin.problemIsNotKnown))
                }
                servicesSection
                processesSection
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 18)
        }
        .task {
            router.reloadAllowlist()
            // A return to the panel shows the read on hand when it is fresh, rather than running
            // pm2 and launchctl again;  the Check button below always reads.
            await admin.refreshIfOlder()
            await processModel.refreshIfNeeded()
        }
    }

    /// The whole reason for the last thing that did not work.  The menu can only hold part
    /// of it,  so its row opens this panel.
    private var lastProblem: String? {
        FleetActionWords.panelProblem(actionState: router.actionState, adminProblem: admin.problem)
    }

    // MARK: The header

    private var header: some View {
        HStack {
            // The sidebar's name,  under the strip that says On The Mac.
            Text(MusterDestination.services.title)
                .font(.largeTitle.weight(.semibold))
            Spacer()
            Button {
                Task { await admin.refresh() }
            } label: {
                Label("Check The Mac's Services", systemImage: "arrow.clockwise")
            }
            .disabled(admin.reading)
            .help("Asks pm2, launchd and BotFleet on the Mac for each service's state.")
        }
    }

    // MARK: What Muster does about a stopped service

    /// Says whether Muster starts services again on its own,  and where to turn that off.
    private var reconcilerLine: some View {
        Text(keepServicesRunning
             ? "Muster starts a service again when its row says Keep Running and it stops, waits longer after each try, and stops trying after 3.\u{00A0} It never stops a service, and it never starts one you stopped from Muster.\u{00A0} Turn this off in Settings."
             : "Muster does not start services on its own, because Keep Services Running is turned off in Settings.")
            .font(.caption)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    // MARK: The server's own card

    /// BotFleet Server's own controls.  It runs on the Mac,  and its name says Server,  so
    /// the card says which machine at every turn.
    ///
    /// The server is stopped by asking the server itself,  because launchd does not
    /// always own the process:  the installed wrapper exits when the harness is already
    /// healthy,  and the desktop app forks its own harness when nothing answers on the
    /// port,  so booting the agent out can leave a server that is still serving.
    private var serverCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Text("BotFleet Server")
                    .font(.headline)
                PlaceBadge(place: .machine(.mac))
                if admin.services != nil {
                    ServiceStateBadge(marker: ServiceStateMarker.make(state: admin.localServiceState.managedState))
                }
            }
            Text(serverStateText)
                .font(.callout)
                .foregroundStyle(.secondary)
            HStack(spacing: 12) {
                // The card and the row are one service on one route.  A state that is not
                // known offers neither:  the owner refreshes instead.
                Button("Start \(FleetHost.mac.onTitle)") {
                    startOnServer(.start)
                }
                .disabled(admin.localServiceState != .stopped || router.isBusy)
                Button("Stop \(FleetHost.mac.onTitle)") {
                    startOnServer(.stop)
                }
                .disabled(admin.localServiceState != .running || router.isBusy)
                Toggle("Start At Mac Login", isOn: Binding(
                    get: { admin.startsAtLogin },
                    set: { wanted in Task { await admin.setStartsAtLogin(wanted) } }
                ))
                .toggleStyle(.switch)
                .disabled(!admin.startupPolicySupported)
            }
            if !admin.startupPolicySupported {
                Text("BotFleet on the Mac is too old to manage BotFleet Server's startup policy.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.secondary.opacity(0.08))
        .cornerRadius(10)
    }

    /// Muster's own row.  Launch Muster At Login is a Muster setting,  not a BotFleet Server
    /// control,  so it sits in its own card rather than inside the server's.
    private var musterCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Muster")
                .font(.headline)
            Toggle("Launch Muster At Login", isOn: Binding(
                get: { admin.launchesAtLogin },
                set: { admin.setLaunchesAtLogin($0) }
            ))
            .toggleStyle(.switch)
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.secondary.opacity(0.08))
        .cornerRadius(10)
    }

    /// What is known about BotFleet Server,  in three states.
    private var serverStateText: String {
        switch admin.localServiceState {
        case .running: return "Running \(FleetHost.mac.inProse)."
        case .stopped: return "Not running \(FleetHost.mac.inProse)."
        case .unknown: return "State not known."
        }
    }

    /// Runs one of the card's two buttons on the same route as the service's row.
    private func startOnServer(_ action: ManagedServiceAction) {
        guard let entry = admin.entries.first(where: { $0.id == FleetServiceRegistry.server.id }),
              let menuAction = router.action(action, on: entry) else { return }
        router.start(menuAction)
    }

    // MARK: The services

    private var servicesSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Every Service \(FleetHost.mac.onTitle)")
                .font(.headline)
            if admin.entries.isEmpty {
                Text(admin.reading
                     ? "Reading the Mac\u{2026}"
                     : "No service on the Mac has been read yet.\u{00A0} Refresh to read them.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                if let line = pm2Line {
                    Text(line)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                ForEach(rowsProblemsFirst, id: \.id) { entry in
                    serviceRow(entry)
                }
            }
        }
    }

    /// The rows,  with the ones that need a look first.  The order inside each half is the
    /// registry's own.
    private var rowsProblemsFirst: [FleetServiceEntry] {
        let entries = admin.entries
        return entries.filter { $0.needsAttention } + entries.filter { !$0.needsAttention }
    }

    /// True for a pm2 application whose state could not be read because pm2 did not answer.
    private func pm2Unread(_ entry: FleetServiceEntry) -> Bool {
        guard admin.pm2Answered == false, case .pm2 = entry.kind else { return false }
        return entry.policy == .alwaysOn
    }

    /// One line above the rows when pm2 did not answer,  saying whether it is there at all,
    /// so nine rows do not each repeat one fact.
    private var pm2Line: String? {
        guard admin.pm2Answered == false else { return nil }
        let count = admin.entries.filter { pm2Unread($0) }.count
        let services = count == 1 ? "1 service" : "\(count) services"
        if admin.pm2Installed {
            return "pm2 did not answer, so \(services) cannot be read or changed."
        }
        return "pm2 is not installed on the Mac, so \(services) cannot be read or changed."
    }

    /// One service,  with the actions that make sense for its state.
    private func serviceRow(_ entry: FleetServiceEntry) -> some View {
        let unread = pm2Unread(entry)
        // pm2 did not answer,  so a button here could only fail:  the line above the rows says so.
        let actions: [FleetAdminAction] = unread ? [] : fleetAdminActions(for: entry)
        return HStack(alignment: .firstTextBaseline, spacing: 12) {
            ServiceStateBadge(marker: entry.marker)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(entry.title)
                        .font(.body.weight(.medium))
                    // How the Mac runs it,  in words.
                    Text(Self.runnerWord(entry.kind))
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Color.secondary.opacity(0.12), in: Capsule())
                }
                Text(entry.summary)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if let note = entry.stateNote {
                    Text(note)
                        .font(.caption)
                        .foregroundStyle(entry.stateNoteIsWarning ? Color.orange : Color.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(entry.reconcilePolicyLine(keepServicesRunning: keepServicesRunning))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if !unread, let why = entry.whyNoActions {
                    Text("No action:  \(why).")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                if !unread, let why = whyActionsAreMissing(entry) {
                    Text(why)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            Spacer()
            HStack(spacing: 8) {
                ForEach(actions) { action in
                    if let menuAction = router.action(action.action, on: entry) {
                        Button(action.title) {
                            router.start(menuAction)
                        }
                        .disabled(router.isBusy)
                        .help("\(action.title) \(entry.title) \(entry.host.inProse)")
                        .accessibilityLabel("\(action.title) \(entry.title) \(entry.host.inProse)")
                    }
                }
            }
        }
        .padding(.vertical, 6)
        .padding(.horizontal, 10)
        .background(Color.secondary.opacity(0.05))
        .cornerRadius(8)
    }

    /// What runs a service on the Mac.
    private static func runnerWord(_ kind: FleetServiceKind) -> String {
        switch kind {
        case .pm2: return "pm2"
        case .launchAgent: return "LaunchAgent"
        }
    }

    /// Why a row shows fewer buttons than its state offers,  or nil when it shows them all.
    private func whyActionsAreMissing(_ entry: FleetServiceEntry) -> String? {
        let routes = fleetAdminActions(for: entry).map { router.action($0.action, on: entry) }
        guard routes.contains(where: { $0 == nil }) else { return nil }
        return MachineMenuCopy.noRouteSentence(allowlist: router.allowlist,
                                               someRouted: routes.contains(where: { $0 != nil }))
    }

    // MARK: The fleet's processes and ports

    /// The census the service rows cannot take:  every BotFleet process on the Mac,
    /// including the helpers no manager is driving any more,  and the ports they hold.
    ///
    /// A service row probes its service through the manager that owns it,  so a helper
    /// left behind when its driver stopped is invisible there.  This section reads the
    /// system instead — `ps` and `lsof`,  through `FleetProcessMonitor` — and offers the
    /// two changes that census supports:  stop a process,  or free the port it holds.
    /// Both go through the monitor's own guards,  which refuse PID 1,  this app,  and
    /// any port the fleet does not hold.
    private var processesSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("Fleet Processes And Ports \(FleetHost.mac.onTitle)")
                    .font(.headline)
                Spacer()
                Button {
                    Task { await processModel.checkProcesses() }
                } label: {
                    Label("Check Processes", systemImage: "arrow.clockwise")
                }
                .disabled(processModel.reading)
                .help("Reads every process and listening port on the Mac and picks out the fleet's.")
            }
            Text("The services above are read through the managers that run them.\u{00A0} A helper whose manager has stopped is reported by nobody, so this census reads the Mac itself:  the fleet's processes, the ones nothing is driving any more, and the ports they are holding.")
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if let problem = processModel.problem {
                problemBox(problem, heading: "A Process Could Not Be Changed")
            }
            if !processModel.hasRead {
                Text(processModel.reading
                     ? "Reading the Mac\u{2026}"
                     : "The fleet's processes have not been read yet.\u{00A0} Check Processes to read them.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else if processModel.snapshot.processes.isEmpty {
                Text("No BotFleet process is running \(FleetHost.mac.inProse) that this census can see.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                if !processModel.orphans.isEmpty {
                    Text("Left Behind — Nothing Is Driving These")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.orange)
                    ForEach(processModel.orphans) { process in
                        processRow(process)
                    }
                }
                let driven = processModel.snapshot.processes.filter { !$0.isOrphan }
                if !driven.isEmpty {
                    Text("Driven By The Fleet")
                        .font(.subheadline.weight(.semibold))
                    ForEach(driven) { process in
                        processRow(process)
                    }
                }
                if !processModel.snapshot.listeners.isEmpty {
                    Text("Ports The Fleet Holds")
                        .font(.subheadline.weight(.semibold))
                    ForEach(processModel.snapshot.listeners) { listener in
                        portRow(listener)
                    }
                }
            }
        }
    }

    /// One process from the census,  with the stop the census supports.
    private func processRow(_ process: FleetProcess) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(process.name)
                        .font(.body.weight(.medium))
                    Text(process.isOrphan ? "left behind" : "fleet")
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(process.isOrphan ? Color.orange : Color.secondary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background((process.isOrphan ? Color.orange : Color.secondary).opacity(0.12), in: Capsule())
                }
                Text(processDetail(process))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Text(process.command)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            Spacer()
            Button("Stop Process") {
                Task { await processModel.stop(process) }
            }
            .disabled(processModel.reading)
            .help("Stops \(process.summary).")
        }
        .padding(.vertical, 6)
        .padding(.horizontal, 10)
        .background(Color.secondary.opacity(0.05))
        .cornerRadius(8)
    }

    /// A process's PID,  its ports and its working directory,  in one line.
    private func processDetail(_ process: FleetProcess) -> String {
        var parts = ["PID \(process.pid)"]
        if !process.ports.isEmpty {
            parts.append(process.ports.count == 1
                         ? "port \(process.ports[0])"
                         : "ports \(process.ports.map(String.init).joined(separator: ", "))")
        }
        if let workingDirectory = process.workingDirectory, !workingDirectory.isEmpty {
            parts.append("working in \(workingDirectory)")
        }
        return parts.joined(separator: ", ")
    }

    /// One port the fleet holds,  with the action that frees it.
    private func portRow(_ listener: PortListener) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(listener.summary)
                .font(.callout)
            Spacer()
            Button("Free Port") {
                Task { await processModel.freePort(listener) }
            }
            .disabled(processModel.reading || listener.pid == nil)
            .help("Stops the fleet process holding port \(listener.port).")
        }
        .padding(.vertical, 6)
        .padding(.horizontal, 10)
        .background(Color.secondary.opacity(0.05))
        .cornerRadius(8)
    }

    // MARK: A refusal

    private func problemBox(_ problem: String, heading: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(heading)
                .font(.callout.weight(.semibold))
            Text(problem)
                .font(.callout)
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background((heading == FleetActionWords.notKnownHeading ? Color.orange : Color.red).opacity(0.08))
        .cornerRadius(8)
    }
}

/// A service's state as a word,  a symbol and a colour,  so it reads at a glance and never by
/// colour alone.
struct ServiceStateBadge: View {
    let marker: ServiceStateMarker

    private var tint: Color {
        switch marker.tone {
        case .good: return .green
        case .bad: return .red
        case .warning: return .orange
        case .neutral: return .secondary
        }
    }

    var body: some View {
        Label(marker.word, systemImage: marker.symbol)
            .font(.caption.weight(.semibold))
            .foregroundStyle(tint)
            .padding(.horizontal, 7)
            .padding(.vertical, 3)
            .background(tint.opacity(0.12), in: RoundedRectangle(cornerRadius: 6))
            .frame(minWidth: 118, alignment: .leading)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(marker.word)
    }
}
