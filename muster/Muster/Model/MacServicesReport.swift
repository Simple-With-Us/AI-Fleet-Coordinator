import Darwin
import Foundation

// The Mac's LaunchAgents,  as Muster reads them.
//
// The file is `~/.local/state/fleet-tools/mac-services.json`:  the Mac's
// `com.jay.fleet-mac-services` agent runs `scripts/fleet-mac-services.py` every five
// minutes,  which lists every agent the fleet expects (each `scripts/launchd/*.plist`
// label and each `mac.agents` label in `scripts/fleet-ops-control.json`) and what
// `launchctl print` says about it.
//
// The rule is the doctor's rule:  a file that cannot be trusted reads as unknown,  never
// as a pass.  Nothing here runs `launchctl` itself:  the file is one local file the
// collector already wrote.  Running controls verify its PID and birth time with the kernel.

// MARK: - The contract

/// The pinned contract for the collector's file.
enum MacServicesContract {
    static let supportedSchemaVersion = 1
    static let expectedTool = "fleet-mac-services"

    /// The collector runs every five minutes,  so three of its runs are the window a file
    /// is current in.
    static let maxAgeSeconds = 15 * 60
}

// MARK: - The rows

/// One LaunchAgent,  as the collector saw it.
struct MacAgent: Decodable, Identifiable, Equatable {
    let label: String
    /// Whether the repository carries a plist for it.
    let plistInRepo: Bool
    /// Whether `~/Library/LaunchAgents/<label>.plist` is there.
    let installed: Bool
    /// Whether launchd has it loaded.
    let loaded: Bool
    private let lifecycleFieldsAreKnown: Bool
    let pid: Int?
    private let pidStartedAt: MacProcessBirth?
    let lastExitStatus: Int?
    /// Whether the allowlist lets Muster start,  stop or restart it.
    let controllable: Bool
    /// Why the collector could not read this agent (`timeout` when its `launchctl print`
    /// timed out),  or nil when it read it.  A value that is not text reads as
    /// `unreadable`:  the key's presence alone says the agent was not observed.
    let error: String?
    /// `reporting` or `updater`,  when the allowlist says what depends on this agent.  Any
    /// other word is not reported.
    let role: String?
    /// What stopping this agent costs,  in owner copy:  one printable-ASCII line of 1 to 200
    /// characters,  as the allowlist gives it.  Text of any other shape is not reported.
    let stopConsequence: String?

    /// The roles the allowlist can give an agent,  the same words the server's units use.
    static let roles: Set<String> = ["reporting", "updater"]
    /// The longest stop consequence the collector carries.
    static let stopConsequenceLimit = 200

    enum CodingKeys: String, CodingKey {
        case label, plistInRepo, installed, loaded, pid, lastExitStatus, controllable, error
        case role, stopConsequence, pidStartedAt
    }

    /// An agent decodes field by field.  A flag that is missing or unreadable is false:
    /// an agent the collector could not prove loaded is not a loaded one,  and a missing
    /// `controllable` is not a permission.
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        label = (try? container.decodeIfPresent(String.self, forKey: .label)) ?? ""
        plistInRepo = (try? container.decodeIfPresent(Bool.self, forKey: .plistInRepo)) == true
        let installedFlag = try? container.decode(Bool.self, forKey: .installed)
        let loadedFlag = try? container.decode(Bool.self, forKey: .loaded)
        installed = installedFlag == true
        loaded = loadedFlag == true
        let reportedPID = try? container.decode(Int.self, forKey: .pid)
        let isIdle = !container.contains(.pid) || (try? container.decodeNil(forKey: .pid)) == true
        let validPID = reportedPID.map { $0 > 0 && Int32(exactly: $0) != nil } == true
        lifecycleFieldsAreKnown = installedFlag != nil && loadedFlag != nil && (isIdle || validPID)
        pid = reportedPID
        let reportedBirth = try? container.decode(MacProcessBirth.self, forKey: .pidStartedAt)
        pidStartedAt = reportedBirth.flatMap { $0.isValid ? $0 : nil }
        lastExitStatus = try? container.decodeIfPresent(Int.self, forKey: .lastExitStatus)
        controllable = (try? container.decodeIfPresent(Bool.self, forKey: .controllable)) == true
        error = MacServicesReport.decodeError(container, forKey: .error)
        let roleWord = try? container.decodeIfPresent(String.self, forKey: .role)
        role = roleWord.flatMap { MacAgent.roles.contains($0) ? $0 : nil }
        let consequence = try? container.decodeIfPresent(String.self, forKey: .stopConsequence)
        stopConsequence = consequence.flatMap { MacAgent.isStopConsequence($0) ? $0 : nil }
    }

    /// One printable-ASCII line of 1 to `stopConsequenceLimit` characters.
    static func isStopConsequence(_ text: String) -> Bool {
        (1...stopConsequenceLimit).contains(text.unicodeScalars.count)
            && text.unicodeScalars.allSatisfy { (0x20...0x7E).contains($0.value) }
    }

    /// What depends on this agent,  from its role,  in a sentence;  nil when it has no role.
    var roleSentence: String? {
        switch role {
        case "reporting": return "This agent writes a report Muster reads."
        case "updater": return "This agent keeps the fleet tools on the Mac up to date."
        default: return nil
        }
    }

    /// What a plan to stop this agent says beyond the general stop warning:  what depends on
    /// it,  then what stopping it costs,  as the allowlist gives them.  Nil when it says neither.
    var stopNote: String? {
        let parts = [roleSentence, stopConsequence].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: ServerStatusCopy.sentenceGap)
    }

    /// The stop note for the plan of `action`,  from the agents the Mac last read:  only for a
    /// stop of a LaunchAgent,  and only from the row of that label.
    static func stopNote(for action: OpsAction, agents: [MacAgent]) -> String? {
        guard case .macAgent(let verb, let label) = action, verb == .stop else { return nil }
        return agents.first { $0.label == label }?.stopNote
    }

    /// True when the plan of `action` may carry a stop note,  so the sheet reads the agents.
    static func mayHaveStopNote(_ action: OpsAction?) -> Bool {
        guard case .macAgent(let verb, _)? = action else { return false }
        return verb == .stop
    }

    /// True when the collector read this agent's launchd state,  so `loaded` is an
    /// observation and not the collector's fallback guess.
    var isObserved: Bool { error == nil && lifecycleFieldsAreKnown }

    var id: String { label }

    /// The state the agent reads as.
    ///
    /// A running agent's last exit describes its previous process.  A loaded agent
    /// without a running process can be healthy between scheduled runs,  or in drift
    /// if its most recent run failed.  Some agents are only installed on certain Macs.
    var state: CellState {
        guard isObserved else { return .unproven }
        if loaded {
            if reportedRunningPID != nil { return .passed }
            if let status = lastExitStatus, status != 0 { return .drift }
            return .passed
        }
        if installed { return .drift }
        return .unproven
    }

    /// What the agent is doing,  in a few words.
    var statusText: String {
        if let error = error {
            return error == "timeout" ? "launchctl timed out" : "launchctl error: \(error)"
        }
        guard isObserved else { return "state could not be read" }
        if loaded {
            if let reportedRunningPID { return "reported running, pid \(reportedRunningPID)" }
            if let status = lastExitStatus {
                return status == 0 ? "loaded, last exit 0" : "last run failed (exit \(status))"
            }
            return "loaded"
        }
        return installed ? "installed, not loaded" : "not installed"
    }

    var previousExitText: String? {
        guard reportedRunningPID != nil, let lastExitStatus, lastExitStatus != 0 else { return nil }
        return "Previous exit code \(lastExitStatus)"
    }

    var needsReview: Bool { state == .drift || !isObserved }

    /// Lifecycle actions are narrower than the allowlist.  For an idle, loaded job, Stop
    /// unloads its schedule and Start runs it without killing an existing process.
    func availableVerbs(
        allowlist: OpsAllowlist?,
        readProcessBirth: (Int) -> MacProcessBirth? = MacProcessBirth.read
    ) -> [OpsVerb] {
        actionAvailability(allowlist: allowlist, readProcessBirth: readProcessBirth).verbs
    }

    func actionAvailability(
        allowlist: OpsAllowlist?,
        readProcessBirth: (Int) -> MacProcessBirth? = MacProcessBirth.read
    ) -> MacAgentActions {
        guard isObserved, installed, controllable, let allowlist else { return .unavailable }
        let matching: [OpsVerb]
        if reportedRunningPID != nil {
            matching = [.stop, .restart]
        } else {
            matching = loaded ? [.start, .stop] : [.start]
        }
        let granted = allowlist.verbs(forMacAgent: label)
        let verbs = matching.filter(granted.contains)
        guard !verbs.isEmpty else { return .unavailable }
        if let reportedRunningPID {
            guard let pidStartedAt, readProcessBirth(reportedRunningPID) == pidStartedAt else { return .needsProcessCheck }
        }
        return .available(verbs)
    }

    func buttonTitle(for verb: OpsVerb) -> String {
        guard loaded, reportedRunningPID == nil else { return verb.title }
        switch verb {
        case .start: return "Run Now"
        case .stop: return "Unload"
        case .restart: return verb.title
        }
    }

    private var reportedRunningPID: Int? {
        guard isObserved, loaded, let pid, pid > 0 else { return nil }
        return pid
    }
}

enum MacAgentActions: Equatable {
    case unavailable
    case needsProcessCheck
    case available([OpsVerb])

    var verbs: [OpsVerb] {
        if case .available(let verbs) = self { return verbs }
        return []
    }
}

/// The kernel's start timeval distinguishes two processes that share a PID over time.
struct MacProcessBirth: Decodable, Equatable {
    var seconds: UInt64
    var microseconds: UInt64

    var isValid: Bool { seconds > 0 && microseconds < 1_000_000 }

    static func read(_ pid: Int) -> Self? {
        guard let processID = Int32(exactly: pid), processID > 0 else { return nil }
        var info = proc_bsdinfo()
        let size = Int32(MemoryLayout.size(ofValue: info))
        guard proc_pidinfo(processID, Int32(PROC_PIDTBSDINFO), 0, &info, size) == size,
              info.pbi_pid == UInt32(processID),
              info.pbi_status != UInt32(SZOMB),
              info.pbi_flags & UInt32(PROC_FLAG_INEXIT) == 0
        else { return nil }
        let birth = Self(seconds: info.pbi_start_tvsec, microseconds: info.pbi_start_tvusec)
        return birth.isValid ? birth : nil
    }
}

enum MacAgentFilter: String, CaseIterable, Identifiable {
    case all = "All Agents"
    case review = "Needs Review"
    case notInstalled = "Not Installed"

    var id: Self { self }

    func rows(in agents: [MacAgent]) -> [MacAgent] {
        rows(in: agents, search: "")
    }

    func rows(in agents: [MacAgent], search: String) -> [MacAgent] {
        let filtered: [MacAgent]
        switch self {
        case .all: filtered = agents.filter(\.needsReview) + agents.filter { !$0.needsReview }
        case .review: filtered = agents.filter(\.needsReview)
        case .notInstalled: filtered = agents.filter { $0.isObserved && !$0.installed && !$0.loaded }
        }
        let needle = search.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !needle.isEmpty else { return filtered }
        return filtered.filter { agent in
            [OpsNames.menuAgentTitle(agent.label), agent.label, agent.statusText]
                .contains { $0.localizedCaseInsensitiveContains(needle) }
        }
    }
}

/// The file,  as the collector writes it.
struct MacServicesReport: Decodable {
    let schemaVersion: Int
    let tool: String
    let generatedAt: String?
    let host: String?
    let agents: [MacAgent]
    /// Why the collector could not read launchd at all (`launchctl_unavailable`),  or nil.
    /// When it is set,  every agent's `loaded` is a guess and not an observation.
    let error: String?

    enum CodingKeys: String, CodingKey {
        case schemaVersion, tool, generatedAt, host, agents, error
    }

    /// The `error` key of a report or an agent:  its text,  `unreadable` when it is there
    /// and not text,  or nil when it is missing or null.
    static func decodeError<Key: CodingKey>(_ container: KeyedDecodingContainer<Key>, forKey key: Key) -> String? {
        guard container.contains(key), (try? container.decodeNil(forKey: key)) == false else { return nil }
        return (try? container.decode(String.self, forKey: key)) ?? "unreadable"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        schemaVersion = try container.decode(Int.self, forKey: .schemaVersion)
        tool = try container.decode(String.self, forKey: .tool)
        generatedAt = try? container.decodeIfPresent(String.self, forKey: .generatedAt)
        host = try? container.decodeIfPresent(String.self, forKey: .host)
        agents = (try? container.decodeIfPresent([MacAgent].self, forKey: .agents)) ?? []
        error = MacServicesReport.decodeError(container, forKey: .error)
    }
}

// MARK: - The reading

/// Everything the Operations tab shows about the Mac's agents,  from one read.
struct MacServicesReading {
    var path: String = ""
    var generatedAt: Date?
    var age: String?
    var isCurrent: Bool = false
    var problem: String?
    /// The agents,  in the file's own order.
    var agents: [MacAgent] = []
    /// The verdict for the whole file.
    var state: CellState = .unknown

    /// How many expected agents are loaded,  counting only agents the collector read.
    var loadedCount: Int { agents.filter { $0.isObserved && $0.loaded }.count }

    /// How many agents the collector could not read.
    var unreadCount: Int { agents.filter { !$0.isObserved }.count }

    /// The fetch shortcut runs the locally installed Doctor on its actual lifecycle route.
    func fetchAction(
        allowlist: OpsAllowlist?,
        now: Date = Date(),
        readProcessBirth: (Int) -> MacProcessBirth? = MacProcessBirth.read
    ) -> OpsAction? {
        let reading = aged(at: now)
        guard reading.isCurrent, reading.problem == nil,
              let agent = reading.agents.first(where: { $0.label == OpsNames.fetchAgentLabel }) else { return nil }
        let verbs = agent.availableVerbs(allowlist: allowlist, readProcessBirth: readProcessBirth)
        guard let verb = verbs.first(where: { $0 == .start || $0 == .restart }) else { return nil }
        return .macAgent(verb: verb, label: agent.label)
    }

    /// Re-evaluate the displayed evidence instead of freezing its original age.
    func aged(at now: Date) -> MacServicesReading {
        var reading = self
        guard let generatedAt else { return reading }
        reading.age = FleetTime.ageText(since: generatedAt, now: now)
        let seconds = now.timeIntervalSince(generatedAt)
        reading.isCurrent = seconds >= -60 && seconds <= Double(MacServicesContract.maxAgeSeconds)
        if !reading.isCurrent { reading.state = .unknown }
        return reading
    }
}

// MARK: - The reader

enum MacServicesReportReader {
    /// Where the collector writes the file.
    static func reportURL(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> URL {
        home
            .appendingPathComponent(".local", isDirectory: true)
            .appendingPathComponent("state", isDirectory: true)
            .appendingPathComponent("fleet-tools", isDirectory: true)
            .appendingPathComponent("mac-services.json", isDirectory: false)
    }

    /// Read the file at a path and say what it means.
    static func read(at url: URL, now: Date = Date()) -> MacServicesReading {
        var reading = MacServicesReading()
        reading.path = url.path
        let gap = ServerStatusCopy.sentenceGap

        let data: Data
        if FileManager.default.fileExists(atPath: url.path) {
            do {
                data = try Data(contentsOf: url)
            } catch {
                reading.problem = "The file could not be read:\(gap)\(error.localizedDescription)"
                return reading
            }
        } else {
            reading.problem = "No saved Mac LaunchAgents report exists at \(url.path).\(gap)Choose Read The Mac's Agents in Background Agents to collect a read-only snapshot; the scheduled collector may not be installed or running."
            return reading
        }

        return parse(data, path: url.path, now: now)
    }

    /// Saved reports and on-demand collector answers use the same contract.
    static func parse(_ data: Data, path: String, now: Date = Date()) -> MacServicesReading {
        var reading = MacServicesReading()
        reading.path = path
        let gap = ServerStatusCopy.sentenceGap

        let report: MacServicesReport
        do {
            report = try JSONDecoder().decode(MacServicesReport.self, from: data)
        } catch {
            reading.problem = "The file could not be read:\(gap)\(error.localizedDescription)"
            return reading
        }

        guard report.schemaVersion == MacServicesContract.supportedSchemaVersion else {
            reading.problem =
                "The file is version \(report.schemaVersion);\(gap)this app reads version \(MacServicesContract.supportedSchemaVersion)."
            return reading
        }
        guard report.tool == MacServicesContract.expectedTool else {
            reading.problem =
                "The file came from \"\(report.tool)\";\(gap)this app reads \"\(MacServicesContract.expectedTool)\"."
            return reading
        }
        guard let generated = report.generatedAt.flatMap(FleetTime.parse) else {
            reading.problem =
                "The file carries no time this app can read,\(gap)so nothing in it is current."
            return reading
        }

        reading.generatedAt = generated
        reading.age = FleetTime.ageText(since: generated, now: now)
        let seconds = Int(now.timeIntervalSince(generated))
        if seconds < -60 {
            reading.problem = "The file is dated in the future,\(gap)so nothing in it is current."
            return reading
        }
        reading.isCurrent = seconds <= MacServicesContract.maxAgeSeconds
        if let error = report.error {
            // launchctl could not be run,  so no agent's state was observed:  the rows are
            // the collector's guesses,  and a guess is not shown as a reading.
            let cause = error == "launchctl_unavailable" ? "launchctl could not be run" : "the collector said \"\(error)\""
            reading.problem =
                "The collector could not read launchd (\(cause)),\(gap)so no agent's state was observed."
            return reading
        }
        reading.agents = report.agents
        reading.state = overall(of: reading)
        return reading
    }

    /// Read the file the collector writes for this user.
    static func readDefault(now: Date = Date()) -> MacServicesReading {
        read(at: reportURL(), now: now)
    }

    /// The worst agent's state,  or unknown when the file is out of its window or empty.
    private static func overall(of reading: MacServicesReading) -> CellState {
        guard reading.isCurrent, !reading.agents.isEmpty else { return .unknown }
        var worst = CellState.passed
        for agent in reading.agents
        where GridBuilder.severityIndex(of: agent.state) < GridBuilder.severityIndex(of: worst) {
            worst = agent.state
        }
        return worst
    }
}

/// Retains refresh requests before deciding whether another metadata reader owns them.
struct OperationsRefreshRequests {
    private(set) var metadataRequested = false
    private(set) var agentsRequested = false
    private(set) var metadataDrainScheduled = false

    mutating func request(collectAgents: Bool) {
        metadataRequested = true
        agentsRequested = agentsRequested || collectAgents
    }

    mutating func beginMetadataRead() { metadataRequested = false }
    mutating func beginAgentRead() { agentsRequested = false }

    func shouldRepeatMetadataRead(completedPasses: Int) -> Bool {
        metadataRequested && completedPasses < 2
    }

    mutating func scheduleMetadataDrainIfNeeded() -> Bool {
        guard metadataRequested, !metadataDrainScheduled else { return false }
        metadataDrainScheduled = true
        return true
    }

    mutating func beginScheduledMetadataDrain() { metadataDrainScheduled = false }
}

/// --dry-run reads launchd and prints JSON without writing a report, installing an
/// agent, or starting or stopping a service.
struct MacServicesCollector {
    var repoRoot: URL
    var home: URL = FileManager.default.homeDirectoryForCurrentUser
    var runner: OpsRunning = OpsProcessRunner()
    static let timeout: TimeInterval = 150

    func invocation(fileManager: FileManager = .default) throws -> OpsInvocation {
        switch TrustedCheckout.lookup(repoRoot: repoRoot, script: "scripts/fleet-mac-services.py", fileManager: fileManager) {
        case .missing(let path):
            throw OpsControlError.helperNotFound(path)
        case .unsafe(let path):
            throw OpsControlError.launchFailed(
                "The Mac services collector is missing or unsafe at \(path).\(ServerStatusCopy.sentenceGap)Choose a repository containing scripts/fleet-mac-services.py in Settings."
            )
        case .found(let root, let script):
            return OpsInvocation(
                executable: OpsControlRoute.interpreter,
                arguments: ["-I", script.path, "--dry-run", "--agents-dir", home.appendingPathComponent("Library/LaunchAgents").path],
                workingDirectory: root.path,
                environment: ["HOME": home.path, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"],
                timeout: Self.timeout
            )
        }
    }

    func collect(now: Date? = nil) async -> MacServicesReading {
        var reading = MacServicesReading()
        reading.path = MacServicesReportReader.reportURL(home: home).path
        do {
            let result = try await runner.run(invocation())
            if result.timedOut {
                reading.problem = "The Mac services collector timed out; no current agent state was obtained."
            } else if result.exitCode != 0 {
                reading.problem = "The Mac services collector failed (exit \(result.exitCode)); no current agent state was obtained."
            } else {
                reading = MacServicesReportReader.parse(Data(result.stdout.utf8), path: "On-demand Mac collection", now: now ?? Date())
            }
        } catch {
            reading.problem = error.localizedDescription
        }
        return reading
    }
}
