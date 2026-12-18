import Foundation
import MusterKit

@main
struct ReleaseHarness {
    @MainActor
    static func main() {
        let path = URL(fileURLWithPath: CommandLine.arguments[1])
        let store = CompanionStore(receiptArchiveURL: path)
        precondition(FileManager.default.fileExists(atPath: path.path))
        precondition(store.snapshot.connection == .disconnected && store.receipts.isEmpty)
        precondition(store.resultText == nil && store.snapshot.allOffers.isEmpty)
        print("Release cannot hydrate Debug receipts")
    }
}
