import MusterKit
import SwiftUI

@main
struct MusterIOSApp: App {
    @State private var store: CompanionStore = {
        #if DEBUG && targetEnvironment(simulator)
        if ProcessInfo.processInfo.arguments.contains("--uitest-fixture"),
           let defaults = UserDefaults(suiteName: "Muster.UI.\(UUID().uuidString)") {
            return CompanionStore(defaults: defaults, receiptArchiveURL: nil)
        }
        #endif
        return CompanionStore()
    }()

    var body: some Scene {
        WindowGroup {
            RootTabs(store: store)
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
