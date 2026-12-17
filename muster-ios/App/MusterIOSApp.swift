import MusterKit
import SwiftUI

@main
struct MusterIOSApp: App {
    @State private var store = CompanionStore()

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
