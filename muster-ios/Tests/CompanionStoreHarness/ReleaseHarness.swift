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

        let mixedPath = URL(fileURLWithPath: CommandLine.arguments[2])
        var locked = true
        let recovered = CompanionStore(receiptArchiveURL: mixedPath, readReceiptArchive: { url in
            if locked { throw NSError(domain: NSPOSIXErrorDomain, code: Int(POSIXErrorCode.EACCES.rawValue)) }
            return try Data(contentsOf: url)
        })
        precondition(recovered.receipts.isEmpty && recovered.receiptStorageWarning != nil)
        locked = false
        recovered.recoverInitialReceiptArchive()
        precondition(recovered.receipts.map(\.id) == ["host-evidence"])
        precondition(recovered.receiptStorageWarning == nil && recovered.resultText == nil)
        precondition(recovered.snapshot.connection == .disconnected && recovered.snapshot.allOffers.isEmpty)
        print("Release recovers only host receipts after unlock")
    }
}
