import MusterKit
import SwiftUI

@main
struct MusterIOSApp: App {
    @State private var connection = ReadOnlyConnection()
    @State private var store: CompanionStore = {
        #if DEBUG && targetEnvironment(simulator)
        if ProcessInfo.processInfo.arguments.contains("--uitest-fixture"),
           let defaults = UserDefaults(suiteName: "Muster.UI.\(UUID().uuidString)") {
            let archive = FileManager.default.temporaryDirectory
                .appendingPathComponent("Muster-UI-\(UUID().uuidString).json")
            return CompanionStore(defaults: defaults, receiptArchiveURL: archive)
        }
        #endif
        return CompanionStore()
    }()

    var body: some Scene {
        WindowGroup {
            RootTabs(store: store)
                .environment(connection)
                .preferredColorScheme(store.theme.scheme)
        }
    }
}

extension CompanionStore.ThemeChoice {
    var scheme: ColorScheme? {
        switch self {
        case .light: return .light
        case .system: return nil
        case .dark: return .dark
        }
    }
}
