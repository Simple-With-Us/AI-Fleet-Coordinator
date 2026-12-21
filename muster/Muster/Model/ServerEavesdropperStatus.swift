import Combine
import Foundation

// The server eavesdropper's status, read on the Mac.
//
// The server's listener (the eavesdropper) runs in a container on the server, and Muster has no
// route into it.  The server's control helper reads the listener's own status file and cuts it
// down to names, counts, tokens and times (`scripts/simple_tools/reduced_status.py`, the
// reduced_status v1 document).  Muster asks for that document over the existing restricted
// route with the read-only verb `server eavesdropper-status server --plan --json`
// (`OpsAction.eavesdropperStatus`).  It changes nothing, so it needs no sheet and no Touch ID.
//
// Every scalar in the document can be null:  the reducer drops a value it cannot vouch for to
// null rather than repair it, and a seat it cannot reduce is left out.  So every field is read on
// its own and as optional, and a missing or null field reads as not reported, never as zero,
// healthy or connected.  The v1 document carries no lease ids, session ids, paths or user ids,
// and nothing here asks for one.

// MARK: - Reading one field at a time

extension KeyedDecodingContainer {
    /// A field, or nil when it is missing, null or not of this type.
    func optionalField<T: Decodable>(_ type: T.Type, _ key: Key) -> T? {
        guard let value = try? decodeIfPresent(type, forKey: key) else { return nil }
        return value
    }

    /// A string with its control characters removed and its length bounded, or nil.
    func optionalText(_ key: Key, limit: Int = 96) -> String? {
        guard let raw = optionalField(String.self, key) else { return nil }
        return EavesdropperStatusText.plain(raw, limit: limit)
    }

    /// A count:  a whole number, zero or more, or nil.
    func optionalCount(_ key: Key) -> Int? {
        guard let value = optionalField(Int.self, key), value >= 0 else { return nil }
        return value
    }

    /// A list read one entry at a time:  an entry that cannot be read is left out and costs no
    /// other.  A list that is missing, null or not a list is empty.
    func lenientList<T: Decodable>(_ type: T.Type, _ key: Key) -> [T] {
        guard let entries = optionalField([LenientEntry<T>].self, key) else { return [] }
        return entries.compactMap { $0.value }
    }
}

/// One list entry, or nil when it cannot be read.
struct LenientEntry<T: Decodable>: Decodable {
    let value: T?

    init(from decoder: Decoder) throws {
        value = try? T(from: decoder)
    }
}

/// The words this file shows, and how a string from the document is made safe to show.
enum EavesdropperStatusText {
    /// What a missing or null field reads as.
    static let notReported = "Not reported"
    static let gap = ServerStatusCopy.sentenceGap

    /// `text` without control or formatting characters, trimmed and cut to `limit` characters,
    /// or nil when nothing is left.  A line break or tab becomes a space, so the words on either
    /// side stay apart, and bidirectional and zero-width marks are dropped (Sentry, PR 1483).
    static func plain(_ text: String, limit: Int) -> String? {
        var scalars = String.UnicodeScalarView()
        for scalar in text.unicodeScalars {
            if CharacterSet.newlines.contains(scalar) || scalar == "\t" {
                scalars.append(" ")
            } else if CharacterSet.controlCharacters.contains(scalar)
                        || scalar.properties.generalCategory == .format {
                continue
            } else {
                scalars.append(scalar)
            }
        }
        let trimmed = String(scalars).trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty else { return nil }
        return String(trimmed.prefix(limit))
    }

    /// A count, or Not reported.
    static func count(_ value: Int?) -> String {
        value.map { String($0) } ?? notReported
    }

    /// The existing listener reason codes, kept independently of the retired status envelope.
    static func cause(_ code: String) -> String? {
        switch code {
        case "operator_credential_rejected":
            return "Zulip refused the Operator's credential."
        case "operator_owner_not_pinned":
            return "The owner is not pinned in the listener's settings, so the Operator does not post."
        case "operator_unavailable":
            // The catch-all for any failed build of the Operator client:  an unreadable
            // credential, not the pinned bot, or an identity it could not confirm.
            return "The listener could not get the Operator ready to post."
        default:
            return nil
        }
    }

    /// A time on the Chicago clock, with month and day when it is not today.
    static func whenText(_ date: Date, now: Date) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "America/Chicago") ?? .current
        if calendar.isDate(date, inSameDayAs: now) {
            return FleetTime.clock(date)
        }
        let parts = calendar.dateComponents([.month, .day], from: date)
        let months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        let month = parts.month.map { months[max(0, min(11, $0 - 1))] } ?? ""
        return "\(month) \(parts.day ?? 0), \(FleetTime.clock(date))"
    }

    /// A time on Jay's clock, or Not reported.
    static func time(_ date: Date?, now: Date) -> String {
        date.map { EavesdropperStatusText.whenText($0, now: now) } ?? notReported
    }
}

// MARK: - The document

/// The reduced_status v1 document, exactly as `reduce_status` writes it:
///
///     {"schema": 1, "generated_at", "instance", "status_updated",
///      "operator_voice": {"available", "code", "since"},
///      "pause": {"paused", "since", "wakes_only", "set_by"}, "pause_file_error",
///      "seats": [{"seat", "bot", "connected", "running", "wake", "paused", "wakes_24h",
///                 "held_back", "jobs", "last_event", "quota": {...}, "leases": [...],
///                 "letters": {"known", "why"}, "routine": {"ready", "auth", "why"} | null}],
///      "skipped": [{"seat", "reason"}], "disabled": [name],
///      "registry_sweep": {"ran_at", "ok", "ended", "error", "stale_after_minutes", "refused",
///                         "refused_platforms": [name]}}
///
/// The document has no schema name of its own:  `schema` is its version, and the helper's answer
/// around it names the verb (`server eavesdropper-status`), which the answer parser checks.
/// `registry_sweep` and each seat's `routine` came later and are additive, so the version stays 1
/// and a document from an older helper simply has neither.
struct ReducedEavesdropperStatus: Decodable, Equatable {
    /// The one version this app reads.
    static let schemaVersion = 1

    /// How long a reading stays current.  The reducer calls the listener's own status stale
    /// after five minutes (`STALE_AFTER_SECONDS = 300`:  the listener rewrites it every two
    /// seconds, so five minutes is a stopped or wedged listener and not a slow one), and the
    /// rollout note says the same.  Muster uses the same window for the age of the server's
    /// answer and for the age of the listener's own status.
    static let freshnessWindow: TimeInterval = 300
    /// How far ahead of this Mac's clock a time may be and still count:  the reducer's own rule
    /// (session BB, PR 1479:  "5 s ahead to 300 s old").  Both machines keep NTP time, so more
    /// than this is a clock problem, not a fresh reading.
    static let aheadTolerance: TimeInterval = 5

    /// The version the document says it is, or nil when it does not say.
    let schema: Int?
    /// When the server's helper reduced the document, as written.
    let generatedAtText: String?
    /// `server` or `mac`, or nil.
    let instance: String?
    /// When the listener last wrote its own status, as written.
    let statusUpdatedText: String?
    let operatorVoice: ServerOperatorVoiceFields?
    /// The global pause (the kill switch).  A pause on one seat shows on that seat.
    let pause: ServerEavesdropperPause?
    /// `invalid` when the listener's pause value had the wrong shape, else nil.
    let pauseFileError: String?
    let seats: [ServerSeatFacts]
    /// Seats the listener did not load, each with a reason word.
    let skipped: [ServerSkippedSeat]
    /// Seats the listener's settings turn off.
    let disabled: [String]
    /// The registry's last stale sweep on the server, or nil from an older helper.
    let registrySweep: ServerRegistrySweepFields?
    /// The registry sweeper's interval and next due time (`AFC-833`), or nil from an older helper.
    let registrySweepSchedule: ServerRegistrySweepScheduleFields?
    /// The Zulip -> Linear living comments mirror's health (`AFC-833`), or nil from an older helper.
    let linearComments: ServerLinearCommentsFields?

    enum CodingKeys: String, CodingKey {
        case schema, instance, pause, seats, skipped, disabled
        case generatedAtText = "generated_at"
        case statusUpdatedText = "status_updated"
        case operatorVoice = "operator_voice"
        case pauseFileError = "pause_file_error"
        case registrySweep = "registry_sweep"
        case registrySweepSchedule = "registry_sweep_schedule"
        case linearComments = "linear_comments"
    }
}

extension ReducedEavesdropperStatus {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        schema = container.optionalField(Int.self, .schema)
        generatedAtText = container.optionalText(.generatedAtText, limit: 40)
        instance = container.optionalText(.instance, limit: 24)
        statusUpdatedText = container.optionalText(.statusUpdatedText, limit: 40)
        operatorVoice = container.optionalField(ServerOperatorVoiceFields.self, .operatorVoice)
        pause = container.optionalField(ServerEavesdropperPause.self, .pause)
        pauseFileError = container.optionalText(.pauseFileError, limit: 24)
        seats = container.lenientList(ServerSeatFacts.self, .seats)
        skipped = container.lenientList(ServerSkippedSeat.self, .skipped)
        disabled = container.lenientList(String.self, .disabled)
            .compactMap { EavesdropperStatusText.plain($0, limit: 32) }
        registrySweep = container.optionalField(ServerRegistrySweepFields.self, .registrySweep)
        registrySweepSchedule = container.optionalField(ServerRegistrySweepScheduleFields.self, .registrySweepSchedule)
        linearComments = container.optionalField(ServerLinearCommentsFields.self, .linearComments)
    }

    /// True when this is the version this app reads.
    var isThisAppsVersion: Bool { schema == Self.schemaVersion }

    /// When the server's helper reduced the document, or nil when it does not say or the time
    /// cannot be read.
    var generatedAt: Date? { generatedAtText.flatMap(FleetTime.parse) }

    /// When the listener last wrote its own status, or nil.
    var statusUpdated: Date? { statusUpdatedText.flatMap(FleetTime.parse) }

    /// How old the server's answer is, or nil when it does not say when it was read.
    func age(now: Date) -> TimeInterval? {
        generatedAt.map { now.timeIntervalSince($0) }
    }

    /// The age as a list shows it (`3m`), or a dash.
    func ageText(now: Date) -> String {
        FleetTime.ageText(since: generatedAt, now: now)
    }

    /// Why the reading is not current, or nil when it is.  The server's answer and the
    /// listener's own status must each be at most `freshnessWindow` old and at most
    /// `aheadTolerance` ahead of `now`, the rule the reducer applies to the listener's status.
    func notCurrentReason(now: Date) -> String? {
        let window = Self.freshnessWindow
        let minutes = Int(window / 60)
        guard let generatedAt else {
            return "The server's answer does not say when it was read, so it is not current."
        }
        let answerAge = now.timeIntervalSince(generatedAt)
        if answerAge > window {
            return "The server read this at \(EavesdropperStatusText.time(generatedAt, now: now)), more than \(minutes) minutes ago, so it is not current."
        }
        if answerAge < -Self.aheadTolerance {
            return "The server's answer is dated \(EavesdropperStatusText.time(generatedAt, now: now)), ahead of this Mac's clock, so it is not current."
        }
        guard let statusUpdated else {
            return "The server's eavesdropper does not say when it last wrote its status, so it is not current."
        }
        let statusAge = now.timeIntervalSince(statusUpdated)
        if statusAge > window {
            return "The server's eavesdropper last wrote its status at \(EavesdropperStatusText.time(statusUpdated, now: now)), more than \(minutes) minutes ago, so it is not current."
        }
        if statusAge < -Self.aheadTolerance {
            return "The server's eavesdropper dated its status \(EavesdropperStatusText.time(statusUpdated, now: now)), ahead of this Mac's clock, so it is not current."
        }
        return nil
    }

    /// True when the reading is current at `now`.
    func isCurrent(now: Date) -> Bool { notCurrentReason(now: now) == nil }

    /// The seat named `name`, matched exactly first and then ignoring case.
    func seat(named name: String) -> ServerSeatFacts? {
        if let exact = seats.first(where: { $0.seat == name }) { return exact }
        let upper = name.uppercased()
        return seats.first { $0.seat.uppercased() == upper }
    }

    /// The skipped entry for `name`, matched the same way.
    func skippedSeat(named name: String) -> ServerSkippedSeat? {
        let upper = name.uppercased()
        return skipped.first { $0.seat == name || $0.seat.uppercased() == upper }
    }

    /// True when the listener's settings turn `name` off.
    func isDisabled(_ name: String) -> Bool {
        let upper = name.uppercased()
        return disabled.contains { $0 == name || $0.uppercased() == upper }
    }

    /// Whether the Operator can post, as the server's eavesdropper says.
    var operatorVoiceReading: ServerOperatorVoice {
        operatorVoice?.reading ?? .notReported
    }

    /// 24-hour router delivery outcomes summed across every seat that reported them (`AFC-835`),
    /// or nil when no seat carried a `wake_outcomes_24h` reading.
    var wakeOutcomesSummary: ServerWakeOutcomesTotals? {
        guard !seats.isEmpty else { return nil }
        let reported = seats.compactMap { seat -> ServerWakeOutcomesFields? in
            guard let outcomes = seat.wakeOutcomes, outcomes.isReported else { return nil }
            return outcomes
        }
        guard !reported.isEmpty else { return nil }
        var delivered = 0
        var undelivered = 0
        var unknown = 0
        var awaiting = 0
        var incomplete = reported.count < seats.count
        for outcomes in reported {
            if let value = outcomes.delivered { delivered += value } else { incomplete = true }
            if let value = outcomes.undelivered { undelivered += value } else { incomplete = true }
            if let value = outcomes.unknown { unknown += value } else { incomplete = true }
            if let value = outcomes.awaiting { awaiting += value } else { incomplete = true }
        }
        return ServerWakeOutcomesTotals(
            delivered: delivered,
            undelivered: undelivered,
            unknown: unknown,
            awaiting: awaiting,
            incomplete: incomplete
        )
    }
}

/// Cross-seat 24-hour wake outcome counts summed from `seats[].wake_outcomes_24h`.
struct ServerWakeOutcomesTotals: Equatable {
    let delivered: Int
    let undelivered: Int
    let unknown: Int
    let awaiting: Int
    /// True when at least one seat omitted or left a bucket null, making sums a floor.
    let incomplete: Bool
}

// MARK: - The Operator's voice and the global pause

/// The document's `operator_voice` block, field by field.
struct ServerOperatorVoiceFields: Decodable, Equatable {
    let available: Bool?
    let code: String?
    let sinceText: String?

    enum CodingKeys: String, CodingKey {
        case available, code
        case sinceText = "since"
    }
}

extension ServerOperatorVoiceFields {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        available = container.optionalField(Bool.self, .available)
        code = container.optionalText(.code, limit: 48)
        sinceText = container.optionalText(.sinceText, limit: 40)
    }

    var reading: ServerOperatorVoice {
        let since = sinceText.flatMap(FleetTime.parse)
        switch available {
        case true?: return .canPost(since: since)
        case false?: return .cannotPost(code: code, since: since)
        case nil: return .notReported
        }
    }
}

/// Whether the Operator can post, as the server's eavesdropper says.  A null `available` is
/// not reported:  the reduced document cannot tell a listener that has not tried yet from one
/// that does not publish the block, so Muster claims neither.
enum ServerOperatorVoice: Equatable {
    case notReported
    case canPost(since: Date?)
    case cannotPost(code: String?, since: Date?)

    var label: String {
        switch self {
        case .notReported: return EavesdropperStatusText.notReported
        case .canPost: return "Can post"
        case .cannotPost: return "Cannot post"
        }
    }

    /// The cause in plain words for the listener's code, when Muster knows the code.
    var cause: String? {
        guard case .cannotPost(let code?, _) = self else { return nil }
        return EavesdropperStatusText.cause(code)
    }
}

/// The document's `pause` block:  the global pause only.
struct ServerEavesdropperPause: Decodable, Equatable {
    let paused: Bool?
    let sinceText: String?
    /// True when the pause stops wakes only.
    let wakesOnly: Bool?
    /// Who set it, as a short word (`cli`, `owner-dm`).
    let setBy: String?

    enum CodingKeys: String, CodingKey {
        case paused
        case sinceText = "since"
        case wakesOnly = "wakes_only"
        case setBy = "set_by"
    }
}

extension ServerEavesdropperPause {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        paused = container.optionalField(Bool.self, .paused)
        sinceText = container.optionalText(.sinceText, limit: 40)
        wakesOnly = container.optionalField(Bool.self, .wakesOnly)
        setBy = container.optionalText(.setBy, limit: 24)
    }

    var since: Date? { sinceText.flatMap(FleetTime.parse) }
}

// MARK: - The registry's stale sweep

/// One platform feed entry inside `registry_sweep.feeds`.
struct ServerRegistrySweepFeed: Decodable, Equatable {
    let name: String
    let ok: Bool?
    let credentialConfigured: Bool?
    let complete: Bool?
    let error: String?
    let agents: Int?
    let stale: Int?
    let invalid: Int?
    let errors: Int?
    let refused: Int?
    let cleanupProtected: Bool?

    enum CodingKeys: String, CodingKey {
        case name, ok, complete, error, agents, stale, invalid, errors, refused
        case credentialConfigured = "credential_configured"
        case cleanupProtected = "cleanup_protected"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        guard let decodedName = container.optionalText(.name, limit: 32) else {
            throw DecodingError.dataCorruptedError(
                forKey: .name, in: container, debugDescription: "A feed with no name is left out."
            )
        }
        name = decodedName
        ok = container.optionalField(Bool.self, .ok)
        credentialConfigured = container.optionalField(Bool.self, .credentialConfigured)
        complete = container.optionalField(Bool.self, .complete)
        error = container.optionalText(.error, limit: 48)
        agents = container.optionalCount(.agents)
        stale = container.optionalCount(.stale)
        invalid = container.optionalCount(.invalid)
        errors = container.optionalCount(.errors)
        refused = container.optionalCount(.refused)
        cleanupProtected = container.optionalField(Bool.self, .cleanupProtected)
    }

    var isProblem: Bool { ok == false }

    var errorText: String? {
        switch error {
        case "native_key_missing"?: return "missing native key"
        case "registry_unavailable"?: return "registry unavailable"
        case "provider_error"?: return "provider error"
        case let other?: return other.replacingOccurrences(of: "_", with: " ")
        case nil: return nil
        }
    }

    var summaryText: String {
        var details: [String] = []
        if let errorText { details.append(errorText) }
        if cleanupProtected == true { details.append("stale cleanup protected") }
        guard !details.isEmpty else { return name }
        return "\(name) (\(details.joined(separator: ", ")))"
    }
}

/// The document's `registry_sweep` block (AFC-721):  the server's one stale sweeper's last pass,
/// as counts.  The reducer never sends the letters, record ids or machines of the chats a pass
/// closed or held back, and nothing here asks for them.  The Mac, and a server before its first
/// pass, send the block with every field null.
struct ServerRegistrySweepFields: Decodable, Equatable {
    /// When the pass ran, as written.
    let ranAtText: String?
    let ok: Bool?
    /// How many chats the pass closed.
    let ended: Int?
    /// The reducer's code for why the pass was not clean (`sweep_share_exceeded`,
    /// `platform_feed_failed`, `registry_unavailable`, `registry_error`), or nil.
    let error: String?
    /// How long a chat must be quiet before the sweep closes it, in minutes.
    let staleAfterMinutes: Int?
    /// How many platform and machine groups the share guard held back.
    let refused: Int?
    /// The platforms of those groups, each once.
    let refusedPlatforms: [String]
    /// Per-platform feed health reported by the sweeper.
    let feeds: [ServerRegistrySweepFeed]

    /// The most platforms the reducer sends (`MAX_SWEEP_PLATFORMS`).
    static let maxPlatforms = 16
    /// The most platform feeds the reducer sends (`MAX_SWEEP_FEEDS`).
    static let maxFeeds = 16
    /// The row's name.
    static let title = "Stale Chat Sweep"

    enum CodingKeys: String, CodingKey {
        case ok, ended, error, refused, feeds
        case ranAtText = "ran_at"
        case staleAfterMinutes = "stale_after_minutes"
        case refusedPlatforms = "refused_platforms"
    }
}

extension ServerRegistrySweepFields {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        ranAtText = container.optionalText(.ranAtText, limit: 40)
        ok = container.optionalField(Bool.self, .ok)
        ended = container.optionalCount(.ended)
        error = container.optionalText(.error, limit: 48)
        staleAfterMinutes = container.optionalCount(.staleAfterMinutes)
        refused = container.optionalCount(.refused)
        refusedPlatforms = Array(
            container.lenientList(String.self, .refusedPlatforms)
                .compactMap { EavesdropperStatusText.plain($0, limit: 24) }
                .prefix(Self.maxPlatforms)
        )
        feeds = Array(
            container.lenientList(ServerRegistrySweepFeed.self, .feeds)
                .prefix(Self.maxFeeds)
        )
    }

    /// Feeds whose last sweep read was not `ok`.
    var failingFeeds: [ServerRegistrySweepFeed] { feeds.filter(\.isProblem) }

    /// When the pass ran, or nil.
    var ranAt: Date? { ranAtText.flatMap(FleetTime.parse) }

    /// True when the block says anything about a pass.  An all-null block (the Mac, or a server
    /// that has not swept yet) is not shown.
    var isReported: Bool { ranAtText != nil || ok != nil || ended != nil }

    /// True when the last pass was not clean.
    var isProblem: Bool { ok == false }

    /// The row's glyph, three ways:  a clean pass, a pass that was not clean, and a pass whose
    /// outcome the server did not report.  An unknown outcome never shows as healthy.
    var symbolName: String {
        switch ok {
        case true?: return "checkmark.circle"
        case false?: return "exclamationmark.triangle"
        case nil: return "questionmark.circle"
        }
    }

    /// The short answer:  OK, or the reducer's error word.
    var label: String {
        switch ok {
        case true?: return "OK"
        case false?: return error ?? "Failed"
        case nil: return EavesdropperStatusText.notReported
        }
    }

    /// What the last pass did, in plain words:  when it ran, how many chats it closed, why it was
    /// not clean, and which platforms the share guard held back.
    func sentence(now: Date) -> String {
        var parts: [String] = []
        if let ranAt {
            parts.append("It last ran at \(EavesdropperStatusText.time(ranAt, now: now)).")
        } else {
            parts.append("It does not say when it last ran.")
        }
        if let ended {
            let chats = ended == 0 ? "no chats" : (ended == 1 ? "1 chat" : "\(ended) chats")
            if let quiet = Self.quietText(staleAfterMinutes) {
                parts.append("It closed \(chats) quiet for more than \(quiet).")
            } else {
                parts.append("It closed \(chats).")
            }
        }
        switch error {
        case "registry_unavailable"?:
            parts.append("The session registry was not there, so it closed nothing.")
        case "registry_error"?:
            parts.append("It could not read or write the session registry, so it closed nothing.")
        case "platform_feed_failed"?:
            if !failingFeeds.isEmpty {
                parts.append("A platform feed failed: \(failingFeeds.map(\.summaryText).joined(separator: ", ")).")
            } else {
                parts.append("A platform feed failed, so the sweep did not finish cleanly.")
            }
        case nil, "sweep_share_exceeded"?:
            if ok == false, error == nil {
                parts.append("It did not finish cleanly, and the server did not say why.")
            }
        case let code?:
            parts.append("It did not finish cleanly (\(code)).")
        }
        let heldBack = (refused ?? 0) > 0 || !refusedPlatforms.isEmpty || error == "sweep_share_exceeded"
        if heldBack {
            if !refusedPlatforms.isEmpty {
                parts.append("Held back: \(refusedPlatforms.joined(separator: ", ")).")
            } else if let refused, refused > 0 {
                // `refused` counts platform-and-machine groups, not platforms.
                parts.append(refused == 1
                    ? "It held back one platform's chats on one machine."
                    : "It held back \(refused) groups of chats, each one platform on one machine.")
            }
            parts.append("The share guard stopped it closing too many of a platform's open chats on one machine at once, so it left those chats open.")
        }
        return parts.joined(separator: EavesdropperStatusText.gap)
    }

    /// `2160` minutes as `36 hours`, any other whole number of minutes as minutes, or nil.
    static func quietText(_ minutes: Int?) -> String? {
        guard let minutes, minutes > 0 else { return nil }
        if minutes % 60 == 0 {
            let hours = minutes / 60
            return hours == 1 ? "1 hour" : "\(hours) hours"
        }
        return minutes == 1 ? "1 minute" : "\(minutes) minutes"
    }
}

/// The document's `registry_sweep_schedule` block (`AFC-833`):  the registry sweeper's interval
/// and next scheduled pass on the server.
struct ServerRegistrySweepScheduleFields: Decodable, Equatable {
    let intervalMinutes: Int?
    let staleAfterMinutes: Int?
    let nextAtText: String?

    enum CodingKeys: String, CodingKey {
        case intervalMinutes = "interval_minutes"
        case staleAfterMinutes = "stale_after_minutes"
        case nextAtText = "next_at"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        intervalMinutes = container.optionalCount(.intervalMinutes).flatMap { $0 > 0 ? $0 : nil }
        staleAfterMinutes = container.optionalCount(.staleAfterMinutes).flatMap { $0 > 0 ? $0 : nil }
        nextAtText = container.optionalText(.nextAtText, limit: 40)
    }

    var nextAt: Date? { nextAtText.flatMap(FleetTime.parse) }

    var isReported: Bool {
        intervalMinutes != nil || staleAfterMinutes != nil || nextAtText != nil
    }
}

/// The document's `linear_comments` block (`AFC-833`):  the server Eavesdropper's Zulip-to-Linear
/// living-comments health.
struct ServerLinearCommentsFields: Decodable, Equatable {
    let state: String?
    let sinceText: String?
    let lastTickText: String?
    let errors: Int?
    let lastError: String?
    let created: Int?
    let updated: Int?

    enum CodingKeys: String, CodingKey {
        case state, since, errors, created, updated
        case lastTick = "last_tick"
        case lastError = "last_error"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        state = container.optionalText(.state, limit: 32)
        sinceText = container.optionalText(.since, limit: 40)
        lastTickText = container.optionalText(.lastTick, limit: 40)
        errors = container.optionalCount(.errors)
        lastError = container.optionalText(.lastError, limit: 48)
        created = container.optionalCount(.created)
        updated = container.optionalCount(.updated)
    }

    var since: Date? { sinceText.flatMap(FleetTime.parse) }
    var lastTick: Date? { lastTickText.flatMap(FleetTime.parse) }

    var isReported: Bool {
        state != nil || sinceText != nil || lastTickText != nil
            || errors != nil || lastError != nil || created != nil || updated != nil
    }
}

/// One seat's `wake_outcomes_24h` block (`AFC-835`):  delivered, undelivered, unknown and awaiting
/// wake counts for the last 24 hours.
struct ServerWakeOutcomesFields: Decodable, Equatable {
    let delivered: Int?
    let undelivered: Int?
    let unknown: Int?
    let awaiting: Int?

    enum CodingKeys: String, CodingKey {
        case delivered, undelivered, unknown, awaiting
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        delivered = container.optionalCount(.delivered)
        undelivered = container.optionalCount(.undelivered)
        unknown = container.optionalCount(.unknown)
        awaiting = container.optionalCount(.awaiting)
    }

    var isReported: Bool {
        delivered != nil || undelivered != nil || unknown != nil || awaiting != nil
    }

    var hasProblems: Bool {
        (undelivered ?? 0) > 0 || (unknown ?? 0) > 0
    }

    var totalKnown: Int {
        (delivered ?? 0) + (undelivered ?? 0) + (unknown ?? 0) + (awaiting ?? 0)
    }

    /// Plain-English breakdown of reported 24h wake outcomes, or nil when all fields are null.
    var compactLabel: String? {
        guard isReported else { return nil }
        var parts: [String] = []
        if let delivered, delivered > 0 { parts.append("\(delivered) delivered") }
        if let undelivered, undelivered > 0 { parts.append("\(undelivered) undelivered") }
        if let unknown, unknown > 0 { parts.append("\(unknown) unknown") }
        if let awaiting, awaiting > 0 { parts.append("\(awaiting) awaiting") }
        if parts.isEmpty {
            return "0 wakes"
        }
        return parts.joined(separator: ", ")
    }
}

// MARK: - One seat

/// One seat of the server's eavesdropper, field by field, with each fact as a reading that
/// says Not reported for a missing or null field.
struct ServerSeatFacts: Decodable, Equatable {
    /// The seat's name, as the listener's settings spell it.  The one field a seat must have.
    let seat: String
    /// The seat's bot, as a short word.
    let bot: String?
    let connected: Bool?
    /// `running`, `stopped` or `unknown`, as the reducer derived it.
    let running: String?
    /// The wake kind word.
    let wake: String?
    let paused: Bool?
    let wakesLastDay: Int?
    let wakeOutcomes: ServerWakeOutcomesFields?
    let heldBack: Int?
    let jobs: Int?
    let lastEventText: String?
    let quota: ServerSeatQuotaFields?
    /// The seat's sessions (the listener's leases), with no lease or session id.
    let sessions: [ServerSeatSession]
    let letters: ServerSeatLetterFields?
    /// Whether the router the seat's wakes go to is ready, or nil when the reducer sent no
    /// routine for the seat (or one it could not read).
    let routine: ServerSeatRoutineFields?
    /// True when the reducer sent the `routine` key at all, null included.  An older reducer
    /// sends none, and then Muster says nothing about the router for any seat.
    let routineReported: Bool

    enum CodingKeys: String, CodingKey {
        case seat, bot, connected, running, wake, paused, jobs, quota, letters, routine
        case sessions = "leases"
        case wakesLastDay = "wakes_24h"
        case wakeOutcomes = "wake_outcomes_24h"
        case heldBack = "held_back"
        case lastEventText = "last_event"
    }
}

extension ServerSeatFacts {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        guard let name = container.optionalText(.seat, limit: 32) else {
            throw DecodingError.dataCorruptedError(
                forKey: .seat, in: container, debugDescription: "A seat with no name is left out."
            )
        }
        seat = name
        bot = container.optionalText(.bot, limit: 24)
        connected = container.optionalField(Bool.self, .connected)
        running = container.optionalText(.running, limit: 24)
        wake = container.optionalText(.wake, limit: 24)
        paused = container.optionalField(Bool.self, .paused)
        wakesLastDay = container.optionalCount(.wakesLastDay)
        wakeOutcomes = container.optionalField(ServerWakeOutcomesFields.self, .wakeOutcomes)
        heldBack = container.optionalCount(.heldBack)
        jobs = container.optionalCount(.jobs)
        lastEventText = container.optionalText(.lastEventText, limit: 40)
        quota = container.optionalField(ServerSeatQuotaFields.self, .quota)
        sessions = container.lenientList(ServerSeatSession.self, .sessions)
        letters = container.optionalField(ServerSeatLetterFields.self, .letters)
        routine = container.optionalField(ServerSeatRoutineFields.self, .routine)
        routineReported = container.contains(.routine)
    }

    /// Whether the seat's wakes go to a ready router, as one plain line can say it.
    var router: ServerSeatRouter {
        if let routine {
            switch routine.ready {
            case true?: return .ready
            case false?: return .notReady(routine.whyText)
            case nil: return .readinessNotReported
            }
        }
        // No routine.  Only a reducer that sends the key can say a seat has none.
        guard routineReported else { return .notSaid }
        switch wakeKind {
        case .capturesOnly: return .captureOnly
        // A seat that wakes through the router always has a routine, so one without is a
        // routine the reducer could not read.
        case .wakes: return .readinessNotReported
        case .other, .notReported: return .notSaid
        }
    }

    var connection: ServerSeatConnection { ServerSeatConnection(connected) }
    var runState: ServerSeatRunState { ServerSeatRunState(token: running) }
    var wakeKind: ServerSeatWake { ServerSeatWake(token: wake) }
    var pauseState: ServerSeatPause { ServerSeatPause(paused) }
    var lastEvent: Date? { lastEventText.flatMap(FleetTime.parse) }
    var quotaReading: ServerSeatQuota { quota?.reading ?? .notReported }
    var letterState: ServerSeatLetters { letters?.reading ?? .notReported }

    /// Wakes in the last day, or Not reported.
    var wakesLastDayText: String { EavesdropperStatusText.count(wakesLastDay) }
    /// Messages held back, or Not reported.
    var heldBackText: String { EavesdropperStatusText.count(heldBack) }
    /// Jobs, or Not reported.
    var jobsText: String { EavesdropperStatusText.count(jobs) }
    /// The bot, or Not reported.
    var botText: String { bot ?? EavesdropperStatusText.notReported }

    /// The last event on Jay's clock, or Not reported.
    func lastEventLabel(now: Date) -> String {
        EavesdropperStatusText.time(lastEvent, now: now)
    }
}

/// Whether a seat's queue is connected.
enum ServerSeatConnection: Equatable {
    case connected
    case notConnected
    case notReported

    init(_ value: Bool?) {
        switch value {
        case true?: self = .connected
        case false?: self = .notConnected
        case nil: self = .notReported
        }
    }

    var label: String {
        switch self {
        case .connected: return "Connected"
        case .notConnected: return "Not connected"
        case .notReported: return EavesdropperStatusText.notReported
        }
    }
}

/// Whether a seat's listener runs, as the reducer derived it:  running when connected, stopped
/// when not, and not known when the listener's status was stale or did not say.
enum ServerSeatRunState: Equatable {
    case running
    case stopped
    case notKnown
    case notReported

    init(token: String?) {
        switch token {
        case "running"?: self = .running
        case "stopped"?: self = .stopped
        case "unknown"?: self = .notKnown
        default: self = .notReported
        }
    }

    var label: String {
        switch self {
        case .running: return "Running"
        case .stopped: return "Stopped"
        case .notKnown: return "Not known"
        case .notReported: return EavesdropperStatusText.notReported
        }
    }
}

/// Whether a server seat Wakes or Captures Only, from the reducer's wake word.
///
/// The reducer still sends the old wake kinds, and every word it sends is read:  `http` is a seat
/// whose routine wakes the right chat, and `inbox` one whose mentions are kept in its inbox.  Any
/// other word is shown as the server wrote it, and never given a meaning Muster does not know.
enum ServerSeatWake: Equatable {
    case wakes
    case capturesOnly
    /// A word the panel gives no meaning to, as the server wrote it.
    case other(String)
    case notReported

    init(token: String?) {
        switch token {
        case nil: self = .notReported
        case "http"?: self = .wakes
        case "inbox"?: self = .capturesOnly
        case let word?: self = .other(word)
        }
    }

    var label: String {
        switch self {
        case .wakes: return "Wakes"
        case .capturesOnly: return "Captures Only"
        case .other(let word): return word
        case .notReported: return EavesdropperStatusText.notReported
        }
    }

    /// The line a seat's row shows:  the kind alone, or the wake word the server sent.
    var rowText: String {
        switch self {
        case .wakes, .capturesOnly: return label
        case .other, .notReported: return "Wake: \(label)"
        }
    }
}

/// A seat's `routine` block:  whether the router the seat's wakes go to is ready.  The reducer
/// sends it only for a seat that wakes through the router, and never the router's address, its
/// detail sentence or its method, so nothing here holds one.  It is about readiness only:  it
/// never says that any one wake reached a chat.
struct ServerSeatRoutineFields: Decodable, Equatable {
    let ready: Bool?
    /// `header`, `bearer`, `hmac-sha256`, `body-token` or `other`, or nil.
    let auth: String?
    /// `routine_not_configured`, `routine_key_refused`, `routine_url_refused` or `other`, or nil.
    let why: String?

    enum CodingKeys: String, CodingKey { case ready, auth, why }
}

extension ServerSeatRoutineFields {
    /// The only `auth` words the reducer sends.
    static let authWords: Set<String> = ["header", "bearer", "hmac-sha256", "body-token", "other"]
    /// The only `why` words the reducer sends.
    static let whyWords: Set<String> = [
        "routine_not_configured", "routine_key_refused", "routine_url_refused", "other",
    ]

    /// The block is judged whole before anything reads it:  a field of the wrong type, or a word
    /// the reducer never sends, throws.  The seat's own reader takes that as no routine, so the
    /// seat says its readiness is not reported, and never shows half a block.  Keys the reducer
    /// never sends (an address, a detail sentence) are not read at all.
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let readyValue = try container.decodeIfPresent(Bool.self, forKey: .ready)
        let authValue = try container.decodeIfPresent(String.self, forKey: .auth)
        let whyValue = try container.decodeIfPresent(String.self, forKey: .why)
        if let word = authValue, !Self.authWords.contains(word) {
            throw DecodingError.dataCorruptedError(
                forKey: .auth, in: container, debugDescription: "not an auth word the reducer sends")
        }
        if let word = whyValue, !Self.whyWords.contains(word) {
            throw DecodingError.dataCorruptedError(
                forKey: .why, in: container, debugDescription: "not a reason word the reducer sends")
        }
        ready = readyValue
        auth = authValue
        why = whyValue
    }

    /// Why the router is not ready, in plain words.
    var whyText: String {
        switch why {
        case "routine_not_configured"?: return "its address or key is not set on the server"
        case "routine_key_refused"?: return "its key cannot be used"
        case "routine_url_refused"?: return "its address cannot be used"
        default: return "the server did not say why"
        }
    }
}

/// Whether a server seat's wakes go to a ready router.  It is about readiness only:  a router
/// that is ready, or that took a wake, has not thereby put the wake in front of a chat, and no
/// line here says it has.
enum ServerSeatRouter: Equatable {
    case ready
    /// Not ready, with the reason in plain words.
    case notReady(String)
    /// The seat wakes through the router, and the server did not say whether it is ready.
    case readinessNotReported
    /// The seat's mentions are kept in its inbox, and nothing wakes it.
    case captureOnly
    /// The seat wakes some other way, or the server is too old to say.
    case notSaid

    /// The one line a seat's row shows, or nil when there is nothing to say.  A seat that only
    /// captures gets no line:  its listener cell already says Captures Only.
    var line: String? {
        switch self {
        case .ready: return "Wakes go to the router, ready"
        case .notReady(let why): return "Wakes go to the router, not ready: \(why)"
        case .readinessNotReported: return "Wakes go to the router, readiness not reported"
        case .captureOnly, .notSaid: return nil
        }
    }

    /// True when the router is not ready.
    var isProblem: Bool {
        if case .notReady = self { return true }
        return false
    }
}

/// Whether a seat is paused (a full pause or a pause of its wakes).
enum ServerSeatPause: Equatable {
    case paused
    case notPaused
    case notReported

    init(_ value: Bool?) {
        switch value {
        case true?: self = .paused
        case false?: self = .notPaused
        case nil: self = .notReported
        }
    }

    var label: String {
        switch self {
        case .paused: return "Paused"
        case .notPaused: return "Not paused"
        case .notReported: return EavesdropperStatusText.notReported
        }
    }
}

/// A seat's `quota` block:  the provider quota an older listener published.  Today's listener
/// runs no model and has no wake gate (AFC-694), so the reducer's block never holds a reading.
struct ServerSeatQuotaFields: Decodable, Equatable {
    let known: Bool?
    let exhausted: Bool?
    /// A percent, 0 to 100.
    let remaining: Int?
    let resetAtText: String?
    /// Never produced by v1 (the source has no such count);  read in case a later reducer does.
    let used: Int?
    let capDay: Int?
    let capHour: Int?
    let source: String?
    let reason: String?

    enum CodingKeys: String, CodingKey {
        case known, exhausted, remaining, used, source, reason
        case resetAtText = "reset_at"
        case capDay = "cap_day"
        case capHour = "cap_hour"
    }
}

extension ServerSeatQuotaFields {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        known = container.optionalField(Bool.self, .known)
        exhausted = container.optionalField(Bool.self, .exhausted)
        remaining = container.optionalCount(.remaining).flatMap { $0 <= 100 ? $0 : nil }
        resetAtText = container.optionalText(.resetAtText, limit: 40)
        used = container.optionalCount(.used)
        capDay = container.optionalCount(.capDay)
        capHour = container.optionalCount(.capHour)
        source = container.optionalText(.source, limit: 24)
        reason = container.optionalText(.reason, limit: 24)
    }

    var reading: ServerSeatQuota {
        switch known {
        case nil: return .notReported
        case false?: return .notKnown
        case true?:
            return .known(
                exhausted: exhausted,
                remainingPercent: remaining,
                resetsAt: resetAtText.flatMap(FleetTime.parse)
            )
        }
    }
}

/// A seat's provider quota.  An absent reading is never an exhausted one.
enum ServerSeatQuota: Equatable {
    case notReported
    /// The listener has no quota reading for this seat, which is every seat since AFC-694.
    case notKnown
    /// Each part can still be nil, which reads as not reported.
    case known(exhausted: Bool?, remainingPercent: Int?, resetsAt: Date?)

    var label: String {
        switch self {
        case .notReported: return EavesdropperStatusText.notReported
        case .notKnown: return "Not known"
        case .known(let exhausted, let remaining, _):
            if exhausted == true { return "Used up" }
            if let remaining { return "\(remaining)% left" }
            if exhausted == false { return "Not used up" }
            return EavesdropperStatusText.notReported
        }
    }
}

/// Whether the session letters of a seat's sessions are known.
struct ServerSeatLetterFields: Decodable, Equatable {
    let known: Bool?
    /// `partial` when some sessions have a letter and some do not, else nil.
    let why: String?

    enum CodingKeys: String, CodingKey { case known, why }
}

extension ServerSeatLetterFields {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        known = container.optionalField(Bool.self, .known)
        why = container.optionalText(.why, limit: 24)
    }

    var reading: ServerSeatLetters {
        switch known {
        case true?: return .allKnown
        case false?: return why == "partial" ? .partial : .notKnown
        case nil: return .notReported
        }
    }
}

enum ServerSeatLetters: Equatable {
    /// Every session has a letter, or the seat has no session.
    case allKnown
    /// Some sessions have a letter and some do not.
    case partial
    /// No session has a letter.
    case notKnown
    case notReported

    var label: String {
        switch self {
        case .allKnown: return "Known"
        case .partial: return "Some known"
        case .notKnown: return "Not known"
        case .notReported: return EavesdropperStatusText.notReported
        }
    }
}

/// One session the server's eavesdropper holds for a seat (a lease row, without its ids).
///
/// It has no title, on purpose:  a server lease's title never leaves the server (session BB's
/// reducer stops emitting it).  An older reducer that still sends `title` is read without it,
/// because the key is not decoded, so no title is ever stored or shown for a server seat.
struct ServerSeatSession: Decodable, Equatable {
    /// The session letter, `A` to `ZZ`.
    let letter: String?
    /// The platform, as a short word (`claude-code`).
    let platform: String?
    let alive: Bool?
    let pending: Int?
    /// `mac`, `server` or `cloud`.
    let verifiedHost: String?
    /// The liveness reason word.
    let why: String?
    let topics: Int?
    let watcher: Bool?

    enum CodingKeys: String, CodingKey {
        case letter, platform, alive, pending, why, topics, watcher
        case verifiedHost = "verified_host"
    }
}

extension ServerSeatSession {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        letter = container.optionalText(.letter, limit: 2)
        platform = container.optionalText(.platform, limit: 24)
        alive = container.optionalField(Bool.self, .alive)
        pending = container.optionalCount(.pending)
        verifiedHost = container.optionalText(.verifiedHost, limit: 24)
        why = container.optionalText(.why, limit: 24)
        topics = container.optionalCount(.topics)
        watcher = container.optionalField(Bool.self, .watcher)
    }

    /// Whether the session is alive, in words.
    var aliveLabel: String {
        switch alive {
        case true?: return "Alive"
        case false?: return "Not alive"
        case nil: return EavesdropperStatusText.notReported
        }
    }

    /// The liveness reason in plain words, or nil for a word Muster does not know.
    var whyText: String? {
        switch why {
        case "ok"?: return "Its session is alive."
        case "wait_grace"?: return "It started a moment ago and is not confirmed yet."
        case "pid_gone"?: return "Its process has ended."
        case "pid_reused"?: return "Its process number now belongs to another process."
        case "ended"?: return "It ended."
        case "no_lease"?: return "It holds no lease."
        case "no_heartbeat"?: return "It has stopped checking in."
        case "not_interactive"?: return "It is not an interactive session."
        default: return nil
        }
    }

    /// The machine it was verified on, in words, or Not reported.
    var verifiedHostLabel: String {
        switch verifiedHost {
        case "mac"?: return "The Mac"
        case "server"?: return "The server"
        case "cloud"?: return "The cloud"
        case "aws"?: return "AWS"
        default: return EavesdropperStatusText.notReported
        }
    }
}

/// A seat the server's eavesdropper did not load, with its reason word.
struct ServerSkippedSeat: Decodable, Equatable {
    let seat: String
    let reason: String?

    enum CodingKeys: String, CodingKey { case seat, reason }
}

extension ServerSkippedSeat {
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        guard let name = container.optionalText(.seat, limit: 32) else {
            throw DecodingError.dataCorruptedError(
                forKey: .seat, in: container, debugDescription: "A skipped seat with no name is left out."
            )
        }
        seat = name
        reason = container.optionalText(.reason, limit: 24)
    }

    /// Why it was skipped, in plain words.
    var cause: String {
        switch reason {
        case "invalid_section"?: return "Its section of the listener's settings is not valid."
        case "invalid_instance"?: return "Its machine setting is not valid."
        case "invalid_enabled"?: return "Its on or off setting is not valid."
        case "invalid_credentials"?: return "Its credential setting is not valid."
        case "invalid_bot"?: return "Its bot setting is not valid."
        case "shared_environment"?: return "It shares a credential setting with another seat."
        case "invalid_environment"?: return "Its credential setting names something that is not valid."
        case "config_problem"?: return "Its settings have a problem."
        default: return "Its settings have a problem the server did not name."
        }
    }
}

// MARK: - Why there is no reading

/// Why the server's helper could not read the eavesdropper's status.  Each word the helper can
/// answer has its cause in plain words;  the word itself stays in the tooltip.
enum ServerEavesdropperUnavailable: Equatable {
    case dockerUnavailable
    case timeout
    case readFailed
    case tooLarge
    case notJSON
    case moduleUnavailable
    case containerNotRunning
    /// A word this app does not know, or none.
    case other(String?)

    /// Every word the helper answers today, in the order the rollout note lists them.
    static let knownCodes = [
        "docker_unavailable", "timeout", "container_not_running", "read_failed",
        "too_large", "not_json", "module_unavailable",
    ]

    init(errorCode: String?) {
        switch errorCode {
        case "docker_unavailable"?: self = .dockerUnavailable
        case "timeout"?: self = .timeout
        case "read_failed"?: self = .readFailed
        case "too_large"?: self = .tooLarge
        case "not_json"?: self = .notJSON
        case "module_unavailable"?: self = .moduleUnavailable
        case "container_not_running"?: self = .containerNotRunning
        default: self = .other(errorCode)
        }
    }

    /// The helper's own word.
    var errorCode: String? {
        switch self {
        case .dockerUnavailable: return "docker_unavailable"
        case .timeout: return "timeout"
        case .readFailed: return "read_failed"
        case .tooLarge: return "too_large"
        case .notJSON: return "not_json"
        case .moduleUnavailable: return "module_unavailable"
        case .containerNotRunning: return "container_not_running"
        case .other(let code): return code
        }
    }

    /// The cause in plain words.
    var cause: String {
        let gap = EavesdropperStatusText.gap
        switch self {
        case .dockerUnavailable:
            return "The server could not run docker, so it could not read its eavesdropper's status."
        case .timeout:
            return "Reading the eavesdropper's status on the server took too long, so the server gave up."
        case .readFailed:
            return "The server could not read its eavesdropper's status."
        case .tooLarge:
            return "The eavesdropper's status on the server is larger than the server will read."
        case .notJSON:
            return "The eavesdropper's status on the server is not in a form the server can read."
        case .moduleUnavailable:
            return "The server's control helper is missing the part that reads the eavesdropper's status.\(gap)It has to be installed beside the helper on the server."
        case .containerNotRunning:
            return "The eavesdropper is not running on the server."
        case .other:
            return "The server could not read its eavesdropper's status, for a reason this app does not know."
        }
    }

    /// The tooltip:  the cause and the helper's own word.
    var help: String {
        "\(cause)\(EavesdropperStatusText.gap)The helper's reason word is \(errorCode ?? "missing")."
    }
}

// MARK: - The reading

/// What the server's eavesdropper status read came to.
enum ServerEavesdropperReading: Equatable {
    /// The document, in the version this app reads.  Whether it is current is judged against
    /// the clock when it is shown (`ReducedEavesdropperStatus.isCurrent(now:)`).
    case read(ReducedEavesdropperStatus)
    /// No document came back, and why, in words:  the route failed, the helper refused (an
    /// older helper does not have the verb) or the answer could not be read.
    case notRead(String)
    /// The server's helper answered that it could not read the status, and why.
    case unavailable(ServerEavesdropperUnavailable)
    /// A document in a version this app does not read, with what it said.
    case notThisAppsVersion(String)

    /// The reading from one run of `server eavesdropper-status`.
    init(outcome: OpsOutcome) {
        if outcome.kind == .unavailable {
            self = .unavailable(ServerEavesdropperUnavailable(errorCode: outcome.errorCode))
            return
        }
        guard outcome.isSuccess(for: .plan) else {
            if outcome.kind == .refused, outcome.detail.lowercased().contains("unknown server verb") {
                self = .notRead("The server's control helper does not have the eavesdropper status read yet, so the server's eavesdropper is not read.")
                return
            }
            let said = outcome.detail.trimmingCharacters(in: .whitespacesAndNewlines)
            self = .notRead(said.isEmpty ? "The server's eavesdropper status could not be read." : said)
            return
        }
        guard let status = outcome.eavesdropperStatus else {
            self = .notRead("The server answered without its eavesdropper's status.")
            return
        }
        self = Self.reading(of: status)
    }

    /// A document checked:  its version, and that it is the server's.
    static func reading(of status: ReducedEavesdropperStatus) -> ServerEavesdropperReading {
        guard status.isThisAppsVersion else {
            let said = status.schema.map { "version \($0)" } ?? "no version"
            return .notThisAppsVersion(
                "The server's eavesdropper status is in a form this version of Muster does not read (\(said)).\(EavesdropperStatusText.gap)Update Muster to read it."
            )
        }
        // The helper always reduces with the instance `server` (`reduce_status(document,
        // ctx.now(), "server")`), even for an empty document, so an answer that does not say
        // `server` does not vouch for being the server's and is not shown as it.
        guard status.instance == "server" else {
            switch status.instance {
            case "mac"?:
                return .notRead("The answer says it is from the Mac's eavesdropper, not the server's, so it is not shown.")
            case nil:
                return .notRead("The answer does not say it is from the server's eavesdropper, so it is not shown.")
            default:
                return .notRead("The answer says it is from another eavesdropper, not the server's, so it is not shown.")
            }
        }
        return .read(status)
    }

    /// The document, when there is one, current or not.  Its document-level facts (the
    /// Operator's voice, the global pause) say nothing about whether they still hold:  show them
    /// as the present state only through `currentStatus(now:)`.
    var status: ReducedEavesdropperStatus? {
        if case .read(let status) = self { return status }
        return nil
    }

    /// The document only when it is current at `now`, else nil.
    func currentStatus(now: Date) -> ReducedEavesdropperStatus? {
        guard let status = status, status.isCurrent(now: now) else { return nil }
        return status
    }

    /// What the reading says about one seat at `now`.  A seat is called not listed, skipped or
    /// turned off only from a current document;  a document that is not current says only that.
    func seat(_ name: String, now: Date) -> ServerSeatReading {
        switch self {
        case .notRead(let why): return .notRead(why)
        case .unavailable(let reason): return .unavailable(reason)
        case .notThisAppsVersion(let why): return .notThisAppsVersion(why)
        case .read(let status):
            let staleWhy = status.notCurrentReason(now: now)
            if let facts = status.seat(named: name) {
                if let why = staleWhy {
                    return .notCurrent(facts, why: why)
                }
                return .read(facts)
            }
            if let why = staleWhy {
                return .notCurrent(nil, why: why)
            }
            if let skipped = status.skippedSeat(named: name) {
                return .notHeld("The server's eavesdropper did not load this seat.\(EavesdropperStatusText.gap)\(skipped.cause)")
            }
            if status.isDisabled(name) {
                return .notHeld("The server's eavesdropper has this seat turned off in its settings.")
            }
            return .notHeld("The server's eavesdropper does not list this seat.")
        }
    }
}

/// What the server's eavesdropper says about one seat.
enum ServerSeatReading: Equatable {
    /// A current reading with the seat's facts.
    case read(ServerSeatFacts)
    /// A reading that is not current, and why it is not, with the seat's last known facts when
    /// that reading held the seat (nil when it did not:  a stale document never says a seat is
    /// not listed).
    case notCurrent(ServerSeatFacts?, why: String)
    /// A current document was read and does not hold this seat:  not listed, skipped or
    /// turned off.
    case notHeld(String)
    case notRead(String)
    case unavailable(ServerEavesdropperUnavailable)
    case notThisAppsVersion(String)

    /// The seat's facts from a current reading only, or nil.  These are the facts a view may
    /// show as the present state.
    var facts: ServerSeatFacts? {
        if case .read(let facts) = self { return facts }
        return nil
    }

    /// The seat's facts from a reading that is not current, or nil.  Their labels (Connected,
    /// Running) say what the last reading said, not what holds now:  a view must never show
    /// them as the present state, only as the last known one beside `explanation`.
    var lastKnownFacts: ServerSeatFacts? {
        if case .notCurrent(let facts, _) = self { return facts }
        return nil
    }

    /// True only for a current reading.
    var isCurrent: Bool {
        if case .read = self { return true }
        return false
    }

    /// The short answer for a cell.
    var label: String {
        switch self {
        case .read: return "Read"
        case .notCurrent: return "Not current"
        case .notHeld: return "Not listed"
        case .notRead: return "Not read"
        case .unavailable: return "Not available"
        case .notThisAppsVersion: return "Not readable"
        }
    }

    /// Why there is no current reading, in words, or nil for a current one.
    var explanation: String? {
        switch self {
        case .read: return nil
        case .notCurrent(_, let why): return why
        case .notHeld(let why), .notRead(let why), .notThisAppsVersion(let why): return why
        case .unavailable(let reason): return reason.cause
        }
    }
}

// MARK: - Reading it

/// Reads the server eavesdropper's status once over the restricted, read-only route.
///
/// Like `OpsResourcePolicyReader`, it bypasses the confirmation sheet, because
/// `eavesdropper-status --plan` cannot change anything and the helper refuses `--yes` for it.
struct ServerEavesdropperStatusReader {
    var runner: OpsRunning = OpsProcessRunner()
    var makeBuilder: () -> OpsCommandBuilder = {
        OpsCommandBuilder(repoRoot: FleetConfigLocation.resolve().repoRoot)
    }

    func read() async -> ServerEavesdropperReading {
        let action = OpsAction.eavesdropperStatus
        do {
            let invocation = try makeBuilder().invocation(for: action, mode: .plan)
            let process = try await runner.run(invocation)
            let outcome = OpsResultParser.parse(process, mode: .plan, action: action, timeout: invocation.timeout)
            return ServerEavesdropperReading(outcome: outcome)
        } catch {
            return .notRead(error.localizedDescription)
        }
    }
}

/// The server eavesdropper's last reading, held for the whole app, with at most one read in
/// flight.  A second request while a read runs waits for that read and starts nothing.  The
/// Seats panel asks it for one seat at a time (`seat(_:)`).
@MainActor
final class ServerEavesdropperStatusStore: ObservableObject {
    /// The one store the app uses.
    static let shared = ServerEavesdropperStatusStore()

    /// How a read is made.  The default asks the server.
    typealias Read = @Sendable () async -> ServerEavesdropperReading

    /// The last reading, or nil before the first one.
    @Published private(set) var reading: ServerEavesdropperReading?
    /// When the last reading came back, on this Mac's clock.
    @Published private(set) var readAt: Date?
    /// Whether a read is running now.
    @Published private(set) var loading = false
    /// The reads this store started.
    private(set) var readsStarted = 0

    /// The read in flight.  It stores its own reading before it ends, so every caller waiting on
    /// it resumes with the reading already in place.
    private var inFlight: Task<Void, Never>?
    private let reader: Read
    private let now: () -> Date

    init(
        reader: @escaping Read = { await ServerEavesdropperStatusReader().read() },
        now: @escaping () -> Date = { Date() }
    ) {
        self.reader = reader
        self.now = now
    }

    /// Read now, unless a read is already running, in which case wait for that one.  Either way
    /// it returns only once the reading is stored.
    func refresh() async {
        if let running = inFlight {
            await running.value
            return
        }
        loading = true
        readsStarted += 1
        let reader = self.reader
        // The shared work is the read and its storing, on the main actor;  the read itself runs
        // off it.  `inFlight` is set below before this body can run, because both are on the
        // main actor and nothing between them suspends.
        let task = Task { @MainActor [weak self] in
            let result = await Task.detached(priority: .utility) {
                await reader()
            }.value
            guard let self else { return }
            self.reading = result
            self.readAt = self.now()
            self.inFlight = nil
            self.loading = false
        }
        inFlight = task
        await task.value
    }

    /// The document only when the last reading is current now, else nil.  Use it, not
    /// `reading?.status`, for the document-level facts (the Operator's voice, the global pause).
    func currentStatus() -> ReducedEavesdropperStatus? {
        reading?.currentStatus(now: now())
    }

    /// Read unless the reading on hand came back less than `maximumAge` ago.
    func refreshIfOlder(than maximumAge: TimeInterval) async {
        if reading != nil, let readAt, now().timeIntervalSince(readAt) < maximumAge {
            return
        }
        await refresh()
    }

    /// What the last reading says about one seat, judged against the clock now.
    func seat(_ name: String) -> ServerSeatReading {
        guard let reading else {
            return .notRead("The server's eavesdropper has not been read yet.")
        }
        return reading.seat(name, now: now())
    }
}
