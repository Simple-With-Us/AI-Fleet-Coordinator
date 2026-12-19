import AppKit
import ServiceManagement
import SwiftUI

@main
struct MusterApp: App {
    @NSApplicationDelegateAdaptor(AppIconFollower.self) private var appIconFollower
    @StateObject private var store: FleetStore
    @StateObject private var monitor: DriftMonitor
    @StateObject private var admin: FleetAdmin
    @StateObject private var router: ServiceActionRouter
    @StateObject private var reconciler: ServiceReconciler
    @StateObject private var watch: PlaceWatch

    @MainActor
    init() {
        // Before the window opens:  forget any split-view column frame saved taller than its
        // window.  Older builds most likely saved such frames while the window overflowed
        // (AFC-616);  they were most likely a consequence, not the cause, and this only
        // clears them
        // (MusterWindowLayout.oversizedSplitViewFrameKeys).
        MusterWindowLayout.forgetOversizedSplitViewFrames(
            in: .standard, screenHeight: NSScreen.screens.map(\.frame.height).max())
        // The owner is asked once,  here,  whether this app may notify them.  An
        // apply that asked on its own path would hold its result until the
        // prompt was answered.
        SystemApplyNotifier.requestPermissionOnce()
        // The Seats panel reads Zulip only as the Operator (AFC-654):  a seat saved by an
        // older build is not read,  and is removed so it cannot look like a choice.
        MusterSettings.removeRetiredZulipSeat()
        let store = FleetStore()
        // The monitor starts here and not with a window:  the menu bar item has to know the
        // Mac before any window has appeared,  and the store's first run is still in flight
        // at this point,  so the monitor hears it land.
        let monitor = DriftMonitor(grid: store)
        monitor.start()
        // The owner's stops are kept in a file,  so Muster never starts a service the owner
        // stopped,  even after Muster quits and comes back.
        let admin = FleetAdmin(ownerStopStore: OwnerStopFile())
        _store = StateObject(wrappedValue: store)
        _monitor = StateObject(wrappedValue: monitor)
        _admin = StateObject(wrappedValue: admin)
        let router = ServiceActionRouter(admin: admin, confirm: { request in
            confirmFleetAction(request)
        })
        _router = StateObject(wrappedValue: router)
        // Updates arrive through Sparkle,  and the install waits while any action runs.
        AppUpdater.shared.start(router: router, admin: admin)
        // Muster starts the Mac's services again when they stop,  only while it runs,  and the
        // setting above turns it off.
        let reconciler = ServiceReconciler.live(admin: admin, router: router, controller: OpsController.shared)
        _reconciler = StateObject(wrappedValue: reconciler)
        _watch = StateObject(wrappedValue: PlaceWatch(onWake: {
            Task { await admin.refresh() }
            // The engine's run after a wake belongs to the drift monitor (GRID-33):  it waits
            // DriftMonitor.wakeRunDelay for the network,  skips the run when one after the wake
            // already covers it,  and never starts a second run while one is in flight.
        }))
    }

    var body: some Scene {
        WindowGroup(id: DriftMenuBarContent.windowID) {
            FleetOverviewView()
                .environmentObject(store)
                .environmentObject(monitor)
                .environmentObject(admin)
                .environmentObject(router)
                // The window reads the same places the menu does,  so the two cannot disagree.
                .environmentObject(watch)
        }
        .defaultSize(width: 1160, height: 760)
        // The window may be as small as the root's minimum and no smaller.  This is a
        // WindowGroup's default, written out so it is visible.  The root's own min/max frame
        // (musterWindowSize) sets that minimum, whatever the panel inside it asks for.
        .windowResizability(.contentMinSize)
        // One window:  the menu brings it forward,  and a second copy would show every
        // plan sheet twice.
        .commands {
            CommandGroup(replacing: .newItem) {}
            CommandGroup(after: .appInfo) { CheckForUpdatesButton() }
            GoCommands()
        }

        // Settings keeps Apple's default, `.contentSize`, so the window should be the size of
        // its fixed-size panes and not resizable (not measured on a real Mac;  a source
        // guard in MusterSettingsLayoutTests keeps this scene free of `windowResizability`).
        Settings {
            MusterSettingsView()
                .environmentObject(store)
                .environmentObject(admin)
        }

        // The menu bar item names both places,  so the owner sees what needs attention and
        // where without opening the window.
        MenuBarExtra {
            DriftMenuBarContent()
                .environmentObject(store)
                .environmentObject(monitor)
                .environmentObject(admin)
                .environmentObject(watch)
                .environmentObject(router)
        } label: {
            DriftMenuBarLabel()
                .environmentObject(monitor)
                .environmentObject(admin)
                .environmentObject(watch)
                .environmentObject(router)
        }
    }
}

/// The Go menu:  Quick Open with Command-K, and each panel with its Command-digit.
///
/// A panel is chosen by writing the saved place, which the window follows, as the menu bar
/// item does, so the menu works with the window closed.
struct GoCommands: Commands {
    @Environment(\.openWindow) private var openWindow
    @FocusedBinding(\.quickOpenShown) private var quickOpenShown: Bool?

    var body: some Commands {
        CommandMenu("Go") {
            Button("Quick Open\u{2026}") {
                // A window takes one sheet at a time, so Command-K waits for the one that is up.
                guard !MusterWindow.hasSheet else { return }
                quickOpenShown = true
            }
                .keyboardShortcut("k", modifiers: .command)
                .disabled(quickOpenShown == nil)
            Divider()
            ForEach(MusterDestination.allCases) { destination in
                GoMenuItem(destination: destination, openWindow: openWindow)
            }
        }
    }
}

/// One panel in the Go menu, with its shortcut when it has one.
private struct GoMenuItem: View {
    let destination: MusterDestination
    let openWindow: OpenWindowAction

    var body: some View {
        if let digit = destination.shortcutDigit {
            button.keyboardShortcut(KeyEquivalent(Character("\(digit)")), modifiers: .command)
        } else {
            button
        }
    }

    private var button: some View {
        Button(destination.title) {
            // The sheet guard is in MusterWindow.show, so this menu and the menu bar item agree.
            MusterWindow.show(destination, openWindow: openWindow)
        }
    }
}

/// Each Settings pane has the same fixed size so the window fits a short screen.
struct MusterSettingsView: View {
    @EnvironmentObject private var admin: FleetAdmin
    @Environment(\.scenePhase) private var scenePhase
    @AppStorage(MusterSettings.themeDefaultsKey) private var theme = ThemeChoice.defaultChoice
    @AppStorage(MusterSettings.shortMenuBarTextDefaultsKey) private var shortMenuBarText = false
    @AppStorage(MusterSettings.keepServicesRunningDefaultsKey) private var keepServicesRunning = true

    var body: some View {
        TabView {
            MusterGeneralPane(
                launchesAtLogin: Binding(get: { admin.launchesAtLogin }, set: { admin.setLaunchesAtLogin($0) }),
                loginItemNeedsApproval: admin.loginItemNeedsApproval,
                loginItemProblem: admin.loginItemProblem,
                keepServicesRunning: $keepServicesRunning,
                openLoginItems: SMAppService.openSystemSettingsLoginItems)
                .tabItem { Label("General", systemImage: "gearshape") }
            MusterFoldersTab()
                .tabItem { Label("Folders", systemImage: "folder") }
            MusterZulipPane()
                .tabItem { Label("Zulip", systemImage: "bubble.left.and.text.bubble.right") }
            MusterAppearancePane(theme: $theme, shortMenuBarText: $shortMenuBarText)
                .tabItem { Label("Appearance", systemImage: "paintbrush") }
            MusterSettingsPane { BuildIdentitySettingsSection() }
                .tabItem { Label("This Build", systemImage: "info.circle") }
            MusterIPhoneTab()
                .tabItem { Label("iPhone", systemImage: "iphone") }
        }
        .onAppear { admin.refreshLoginItem() }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { admin.refreshLoginItem() }
        }
        // The Settings window follows the same stored theme as the main window (AFC-592).
        .preferredColorScheme(theme.colorScheme)
    }
}

/// The Folders tab.  It is its own view, with no store, so a store refresh never runs the
/// folder checks again:  they run when the tab is built and when a folder setting changes.
/// The checks are a few file-existence stats on the local disk.
struct MusterFoldersTab: View {
    @AppStorage(MusterSettings.repoRootDefaultsKey) private var repoRoot = ""
    @AppStorage(MusterSettings.scriptsDirectoryDefaultsKey) private var scriptsDir = ""

    var body: some View {
        // Read here so the tab is rebuilt when a folder is chosen or reset:  the resolvers
        // below read the same defaults these properties write.
        let _ = (repoRoot, scriptsDir)
        MusterFoldersPane(
            checkout: SettingsCopy.checkoutRow(FleetConfigLocation.resolveWithSource(),
                                               engineRoot: EngineLocator.locate()?.root),
            scripts: SettingsCopy.scriptsRow(FleetViewService.resolveScripts()),
            choose: { folder, path in
                switch folder {
                case .checkout: repoRoot = path
                case .scripts: scriptsDir = path
                }
            },
            useDefault: { folder in
                switch folder {
                case .checkout: repoRoot = ""
                case .scripts: scriptsDir = ""
                }
            })
    }
}

/// The iPhone tab.  The owner key and the applied trust list are Milestone 1 work this Mac has
/// not done yet, so the pane shows its empty state for the fingerprint and the paired devices
/// until a key store hands them in;  the switch, the hub address and the last publish time are
/// the bridge's own settings.
struct MusterIPhoneTab: View {
    @AppStorage(BridgeSettingsKeys.enabled) private var bridgeEnabled = false
    @AppStorage(BridgeSettingsKeys.hubURL) private var hubURLText = ""
    @State private var lastPublishAt: Date? = BridgeSettingsStore().load().lastPublishAt

    var body: some View {
        MusterIPhonePane(
            bridgeEnabled: $bridgeEnabled,
            hubURLText: $hubURLText,
            ownerKeyFingerprint: nil,
            pairedDevices: [],
            lastPublishAt: lastPublishAt)
    }
}
