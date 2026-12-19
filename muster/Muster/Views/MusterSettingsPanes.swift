import SwiftUI
import UniformTypeIdentifiers

/// The Settings window's sizes.  Every pane is one fixed size, so the window should be the
/// same on every Mac and no taller than a short screen (not measured on a real Mac:  the
/// tests host each pane in a plain window, see MusterSettingsLayoutTests).
enum MusterSettingsLayout {
    static let paneWidth: CGFloat = 520
    /// Tall enough for the Folders pane with every warning showing and the worst-case This
    /// Build pane (606 pt on the CI runner), so no pane hides anything below the fold.
    static let paneHeight: CGFloat = 640
    /// The title bar and the tab toolbar of the Settings scene.  No test runs the scene, so
    /// this is an allowance, not a measurement (MusterSettingsLayoutTests).
    static let chromeAllowance: CGFloat = 110
    /// The shortest screen the window must fit:  1280 by 800 less the menu bar.  The Dock is
    /// left out on purpose:  with a bottom Dock on such a screen, the last lines of the
    /// worst-case Folders pane can sit under the Dock (not measured).
    static let shortestWindow: CGFloat = 768
}

/// Which folder setting a button acts on.
enum SettingsFolder { case checkout, scripts }

/// One folder setting as the window shows it.
struct FolderRowModel: Equatable {
    /// The folder Muster uses, or nil when it found none.
    var path: String?
    /// Where that folder came from, in plain words.
    var sourceLine: String
    /// Why the folder will not work, when it will not.
    var problem: String?
    /// Anything else the owner should know, such as the main window's checks using another folder.
    var note: String?
    /// True when a folder is chosen here, so Use Default has something to undo.
    var hasChoice: Bool
}

/// The words of the Settings window.  Internal key names appear only in the tooltips.
enum SettingsCopy {
    static let gap = "\u{00A0} "
    static func join(_ sentences: String...) -> String { sentences.joined(separator: gap) }

    static let notFound = "Not Found"
    static let chosen = "You chose this folder."
    static let opened = "Set when Muster was opened, because no folder is chosen here."
    static let openedOverChoice = join(
        "Set when Muster was opened, so the folder chosen here is not used.",
        "The folder chosen here is used once Muster is opened without that setting.")
    static let openedSameAsChoice = "Set when Muster was opened, and the same as the folder chosen here."
    /// Said before the row's own line when a folder set at launch had no scripts and was passed over.
    static let openedSkipped = "A folder was set when Muster was opened, but it has no fleet scripts."
    static let usual = "The usual place, because no folder is chosen here."
    static let chosenSkipped = "The folder you chose has no fleet scripts, so Muster uses the usual place."
    static let chosenMissing = "The folder you chose has no fleet scripts."
    static let usualMissing = "No folder is chosen, and the usual place has no fleet scripts."

    static let checkoutTitle = "Fleet Checkout"
    static let checkoutHelper = join(
        "Muster uses this checkout for fixes, Mac service controls, and Mac platform inventory in Seat Setup.",
        "Seat Check uses the engine Muster found when it opened.")
    static let checkoutTooltip = join(
        "Saved as \(FleetConfigLocation.defaultsKey).",
        "\(FleetConfigLocation.environmentKey) is used only when nothing is saved.")
    static let checkoutProblem = join(
        "Muster cannot find the fleet tools in this folder.",
        "Choose the folder of the fleet checkout.")
    static func checksElsewhere(_ path: String) -> String {
        "The Seat Check engine is running from \(path)."
    }

    static let scriptsTitle = "Fleet Scripts"
    static let scriptsHelper = join(
        "Muster reads lanes, pull requests and claims with the scripts in this folder.",
        "It is usually the scripts folder inside the fleet checkout.")
    static let scriptsTooltip = join(
        "Saved as \(MusterSettings.scriptsDirectoryDefaultsKey).",
        "\(MusterSettings.scriptsDirectoryEnvironmentKey) comes first when it holds the scripts.")
    static let scriptsProblem = join(
        "Muster cannot find the fleet scripts, so it reads no lanes, pull requests or claims.",
        "Choose the scripts folder inside the fleet checkout.")

    /// Zulip has no seat to choose (AFC-654):  the Seats panel reads only as the Operator.
    static let zulipHelper = join(
        "The Seats panel reads Zulip only as the Operator, through simple-chat's read-only Operator service.",
        "There is no seat to choose, and it never reads as an agent seat or as you.",
        "When the Operator read is unavailable, the panel says why and reads nothing else.",
        "Muster only reads, and never posts.")
    static let zulipTooltip = join(
        "A saved \(MusterSettings.retiredZulipSeatDefaultsKey) is removed at launch.",
        "\(MusterSettings.retiredZulipSeatEnvironmentKey) is no longer read.")

    static let loginApprovalNeeded = "macOS requires approval in Login Items before Muster can open at login."
    static let servicesHelper = join(
        "Muster can start eligible Mac services while it runs.",
        "For services marked Keep Running, it waits longer after each try and stops after three attempts.",
        "Services you stop in Muster stay stopped.")
    static let shortMenuBarHelper = "Reads M OK \u{00B7} S ? in place of Mac OK \u{00B7} Server ?, for a crowded menu bar."

    // Settings ▸ iPhone (design section 1, "New on the Mac:  Settings ▸ iPhone").  The pane
    // shows the bridge switch, the hub address, this Mac's owner-key fingerprint in full, the
    // paired devices and the last publish time.  It never shows a secret value.
    static let iphoneTitle = "iPhone"
    static let bridgeToggle = "Publish Readings To The Hub"
    static let bridgeHelper = join(
        "Muster publishes this Mac's readings to the hub and answers the phone's read requests.",
        "It is off until you turn it on here.",
        "While it is off Muster reads no key and makes no request.")
    static let hubTitle = "Hub"
    static let hubURLTitle = "Hub Address"
    static let hubURLHelper = join(
        "The hub's https address.",
        "Muster refuses a plain http address, because a reading would travel in the clear.")
    static let ownerKeyTitle = "Owner Key Fingerprint"
    static let ownerKeyNone = "This Mac has no owner key yet."
    static let pairedDevicesTitle = "Paired Devices"
    static let noPairedDevices = "No device is paired with this Mac."
    static let lastPublishTitle = "Last Publish"
    static let neverPublished = "Muster has not published anything yet."

    static func checkoutRow(_ resolution: FleetConfigLocation.Resolution, engineRoot: URL?,
                            fileManager: FileManager = .default) -> FolderRowModel {
        let path = resolution.location.repoRoot.standardizedFileURL.path
        let usable = (try? resolution.location.validate(fileManager: fileManager)) != nil
        let line: String
        switch resolution.source {
        case .chosen: line = chosen
        case .environment: line = opened
        case .standard: line = usual
        }
        var note: String?
        // Compared by canonical path, as the scripts row is, so a symlink or a trailing slash
        // is not called another folder.
        if let engine = engineRoot?.standardizedFileURL.path,
           FleetViewService.canonicalPath(engine) != FleetViewService.canonicalPath(path) {
            note = checksElsewhere(engine)
        }
        return FolderRowModel(path: path, sourceLine: line, problem: usable ? nil : checkoutProblem,
                              note: note, hasChoice: resolution.source == .chosen)
    }

    static func scriptsRow(_ resolution: FleetViewService.ScriptsResolution) -> FolderRowModel {
        let hasChoice = resolution.chosen != nil
        // A folder set at launch that has no scripts is passed over;  say so before the rest.
        func said(_ line: String) -> String { resolution.environmentSkipped ? join(openedSkipped, line) : line }
        guard let directory = resolution.directory, let source = resolution.source else {
            return FolderRowModel(path: nil, sourceLine: said(hasChoice ? chosenMissing : usualMissing),
                                  problem: scriptsProblem, note: nil, hasChoice: hasChoice)
        }
        let line: String
        switch (source, resolution.chosenButUnused) {
        case (.environment, true): line = openedOverChoice
        case (.environment, false): line = hasChoice ? openedSameAsChoice : opened
        case (.chosen, _): line = chosen
        case (.standard, true): line = chosenSkipped
        case (.standard, false): line = usual
        }
        return FolderRowModel(path: directory.path, sourceLine: said(line), problem: nil, note: nil, hasChoice: hasChoice)
    }
}

/// One Settings pane:  a grouped Form of the window's one fixed size.  It scrolls only if
/// its content outgrows that size.
struct MusterSettingsPane<Content: View>: View {
    private let content: Content
    init(@ViewBuilder content: () -> Content) { self.content = content() }

    var body: some View {
        Form { content }
            .formStyle(.grouped)
            .frame(width: MusterSettingsLayout.paneWidth, height: MusterSettingsLayout.paneHeight)
    }
}

/// A folder setting:  the folder in use, where it came from, and the two buttons.
struct MusterFolderSection: View {
    let title: String
    let helper: String
    let tooltip: String
    let row: FolderRowModel
    let choose: () -> Void
    let useDefault: () -> Void

    var body: some View {
        Section {
            LabeledContent("Folder") {
                Text(row.path ?? SettingsCopy.notFound)
                    .font(.system(size: 11, design: .monospaced))
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                    .help(row.path ?? "")
            }
            Text(row.sourceLine).font(.caption).foregroundStyle(.secondary)
            if let problem = row.problem {
                Label(problem, systemImage: "exclamationmark.triangle.fill")
                    .font(.caption).foregroundStyle(.orange)
            }
            if let note = row.note {
                Text(note).font(.caption).foregroundStyle(.secondary)
            }
            HStack {
                Button("Choose Folder\u{2026}", action: choose)
                    .accessibilityLabel("Choose \(title) Folder")
                Button("Use Default", action: useDefault)
                    .accessibilityLabel("Use Default \(title) Folder")
                    .disabled(!row.hasChoice)
            }
            Text(helper).font(.caption).foregroundStyle(.secondary).help(tooltip)
        } header: {
            Text(title).help(tooltip)
        }
    }
}

struct MusterFoldersPane: View {
    let checkout: FolderRowModel
    let scripts: FolderRowModel
    let choose: (SettingsFolder, String) -> Void
    let useDefault: (SettingsFolder) -> Void
    // One importer for both buttons:  a second `.fileImporter` on the same view is not
    // reliably presented.  The target is kept apart from the flag that presents it.
    @State private var picking = false
    @State private var target: SettingsFolder = .checkout

    var body: some View {
        MusterSettingsPane {
            MusterFolderSection(title: SettingsCopy.checkoutTitle, helper: SettingsCopy.checkoutHelper,
                                tooltip: SettingsCopy.checkoutTooltip, row: checkout,
                                choose: { target = .checkout; picking = true },
                                useDefault: { useDefault(.checkout) })
            MusterFolderSection(title: SettingsCopy.scriptsTitle, helper: SettingsCopy.scriptsHelper,
                                tooltip: SettingsCopy.scriptsTooltip, row: scripts,
                                choose: { target = .scripts; picking = true },
                                useDefault: { useDefault(.scripts) })
        }
        .fileImporter(isPresented: $picking, allowedContentTypes: [.folder]) { result in
            // The app is not sandboxed (project.yml ENABLE_APP_SANDBOX: NO), so a plain path is enough.
            if case .success(let url) = result { choose(target, url.standardizedFileURL.path) }
        }
    }
}

struct MusterGeneralPane: View {
    @Binding var launchesAtLogin: Bool
    var loginItemNeedsApproval: Bool
    var loginItemProblem: String?
    @Binding var keepServicesRunning: Bool
    var openLoginItems: () -> Void

    var body: some View {
        MusterSettingsPane {
            Section("Startup") {
                Toggle("Launch Muster At Login", isOn: $launchesAtLogin)
                if loginItemNeedsApproval {
                    Text(SettingsCopy.loginApprovalNeeded)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Button("Open Login Items\u{2026}", action: openLoginItems)
                }
                if let loginItemProblem {
                    Label {
                        Text("Muster could not change its login item.\u{00A0} \(loginItemProblem)")
                    } icon: {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .foregroundStyle(.orange)
                    }
                    .font(.caption)
                }
            }
            Section("Service Recovery") {
                Toggle("Keep Services Running", isOn: $keepServicesRunning)
                Text(SettingsCopy.servicesHelper)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }
}

struct MusterZulipPane: View {
    var body: some View {
        MusterSettingsPane {
            Section {
                LabeledContent("Reads As", value: ChatLocator.readingIdentity)
                Text(SettingsCopy.zulipHelper).font(.caption).foregroundStyle(.secondary)
                    .help(SettingsCopy.zulipTooltip)
            } header: { Text("Zulip").help(SettingsCopy.zulipTooltip) }
        }
    }
}

struct MusterAppearancePane: View {
    @Binding var theme: ThemeChoice
    @Binding var shortMenuBarText: Bool

    var body: some View {
        MusterSettingsPane {
            Section("Appearance") {
                Picker("Theme", selection: $theme) {
                    ForEach(ThemeChoice.allCases) { choice in Text(choice.title).tag(choice) }
                }
                .pickerStyle(.segmented)
                Toggle("Short Menu Bar Text", isOn: $shortMenuBarText)
                Text(SettingsCopy.shortMenuBarHelper)
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}

/// Settings ▸ iPhone:  the bridge switch, the hub address, this Mac's owner-key fingerprint in
/// full, the paired devices from the applied trust list, and the last publish time.
///
/// It takes bindings and plain values, like every other pane, so the test bundle compiles it.
/// No secret value is shown here:  a fingerprint is the hash of a public key, and a device row
/// carries an id and a name.
struct MusterIPhonePane: View {
    @Binding var bridgeEnabled: Bool
    @Binding var hubURLText: String
    var ownerKeyFingerprint: String?
    var pairedDevices: [BridgePairedDevice]
    var lastPublishAt: Date?

    /// The owner's clock:  America/Chicago, 12-hour, no zone label.
    private static let publishFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US")
        formatter.timeZone = TimeZone(identifier: "America/Chicago")
        formatter.dateFormat = "MMM d, yyyy h:mm a"
        return formatter
    }()

    var body: some View {
        MusterSettingsPane {
            Section {
                Toggle(isOn: $bridgeEnabled) { Text(SettingsCopy.bridgeToggle) }
                Text(SettingsCopy.bridgeHelper)
                    .font(.caption).foregroundStyle(.secondary)
            } header: {
                Text(SettingsCopy.iphoneTitle)
            }
            Section {
                TextField(text: $hubURLText) { Text(SettingsCopy.hubURLTitle) }
                    .font(.system(size: 11, design: .monospaced))
                    .textSelection(.enabled)
                Text(SettingsCopy.hubURLHelper)
                    .font(.caption).foregroundStyle(.secondary)
            } header: {
                Text(SettingsCopy.hubTitle)
            }
            Section {
                if let fingerprint = ownerKeyFingerprint, !fingerprint.isEmpty {
                    Text(fingerprint)
                        .font(.system(size: 11, design: .monospaced))
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    Text(SettingsCopy.ownerKeyNone)
                        .font(.caption).foregroundStyle(.secondary)
                }
            } header: {
                Text(SettingsCopy.ownerKeyTitle)
            }
            Section {
                if pairedDevices.isEmpty {
                    Text(SettingsCopy.noPairedDevices)
                        .font(.caption).foregroundStyle(.secondary)
                } else {
                    ForEach(pairedDevices) { device in
                        LabeledContent { Text(device.deviceId) } label: { Text(device.name) }
                    }
                }
            } header: {
                Text(SettingsCopy.pairedDevicesTitle)
            }
            Section {
                if let lastPublishAt {
                    Text(Self.publishFormatter.string(from: lastPublishAt))
                } else {
                    Text(SettingsCopy.neverPublished)
                        .font(.caption).foregroundStyle(.secondary)
                }
            } header: {
                Text(SettingsCopy.lastPublishTitle)
            }
        }
    }
}
