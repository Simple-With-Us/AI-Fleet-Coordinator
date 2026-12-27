import Foundation
import MusterKit

/// Mutable state a harness closure shares with the store.  The store reads and writes the
/// archive off the main actor, so a closure it holds must be sendable.
final class Box<Value>: @unchecked Sendable {
    var value: Value
    init(_ value: Value) { self.value = value }
}

@main
struct ReleaseHarness {
    @MainActor
    static func main() async {
        let path = URL(fileURLWithPath: CommandLine.arguments[1])
        let store = CompanionStore(receiptArchiveURL: path)
        precondition(FileManager.default.fileExists(atPath: path.path))
        precondition(store.snapshot.connection == .disconnected && store.receipts.isEmpty)
        precondition(store.resultText == nil && store.snapshot.allOffers.isEmpty)
        print("Release cannot hydrate Debug receipts")

        let mixedPath = URL(fileURLWithPath: CommandLine.arguments[2])
        let locked = Box(true)
        let recovered = CompanionStore(receiptArchiveURL: mixedPath, readReceiptArchive: { url in
            if locked.value { throw NSError(domain: NSPOSIXErrorDomain, code: Int(POSIXErrorCode.EACCES.rawValue)) }
            return try Data(contentsOf: url)
        })
        precondition(recovered.receipts.isEmpty && recovered.receiptStorageWarning != nil)
        locked.value = false
        await recovered.recoverInitialReceiptArchive()
        precondition(recovered.receipts.map(\.id) == ["host-evidence"])
        precondition(recovered.receiptStorageWarning == nil && recovered.resultText == nil)
        precondition(recovered.snapshot.connection == .disconnected && recovered.snapshot.allOffers.isEmpty)
        print("Release recovers only host receipts after unlock")
    }
}
