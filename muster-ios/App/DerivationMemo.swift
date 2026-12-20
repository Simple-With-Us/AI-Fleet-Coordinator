import Foundation

/// Remembers one derived value, so a body pass that did not change its inputs does not
/// rebuild it.
///
/// A screen keeps one of these in `@State`, which makes the memo live exactly as long as
/// the screen does.  The memo is a plain class: writing to it during a body pass
/// invalidates nothing, and a caller that reads the same key twice pays for the work
/// once.  The key must name every input the derivation reads, or the screen would show
/// a stale answer.
final class DerivationMemo<Key: Equatable, Value> {
    private var stored: (key: Key, value: Value)?

    func value(for key: Key, _ build: () -> Value) -> Value {
        if let stored, stored.key == key { return stored.value }
        let made = build()
        stored = (key, made)
        return made
    }
}
