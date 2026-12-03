import AppKit
import SwiftUI
import XCTest

/// Apps & Work's filter row (owner's screenshot, November 7, 2026:  the App Kind control's first
/// segment was cut at the pane's left edge, reading "ps", and its last segment ran under the
/// filter field).  The row is hosted at the narrowest detail pane the window allows and at a
/// wide one, and every control must sit inside the row without overlapping another.
///
/// Every run prints `PROBE filter-bar` lines with the frames behind each assertion.
@MainActor
final class FleetViewFilterBarTests: XCTestCase {
    /// The narrowest detail pane:  the window's minimum width, less the widest sidebar and the
    /// page's 24 pt padding on each side.
    static let narrowestRow = MusterWindowLayout.minWidth - MusterWindowLayout.sidebarMaxWidth - 48
    /// A full-screen window on a large display, with the sidebar at its ideal width.
    static let wideRow: CGFloat = 1600 - MusterWindowLayout.sidebarIdealWidth - 48

    private struct Frames {
        let row: NSRect
        let segmented: NSRect
        let field: NSRect
        let checkbox: NSRect
        var reset: NSRect?
    }

    private func fmt(_ r: NSRect) -> String {
        String(format: "x=%.1f y=%.1f w=%.1f h=%.1f", Double(r.minX), Double(r.minY), Double(r.width), Double(r.height))
    }

    private func descendants(of view: NSView) -> [NSView] {
        view.subviews.flatMap { [$0] + descendants(of: $0) }
    }

    /// Hosts the row `width` wide, lays it out and returns each control's frame in the row's
    /// own coordinates.
    private func layOut(width: CGFloat, initialFilter: FleetViewFilter = FleetViewFilter()) throws -> Frames {
        _ = NSApplication.shared
        var filter = initialFilter
        var measured: [FleetViewFilterBounds.Control: CGRect] = [:]
        let binding = Binding(get: { filter }, set: { filter = $0 })
        let content = FleetViewFilterBar(filter: binding)
            .frame(width: width)
            .overlayPreferenceValue(FleetViewFilterBounds.self) { bounds in
                GeometryReader { geometry in
                    let frames = bounds.mapValues { geometry[$0] }
                    Color.clear.onChange(of: frames, initial: true) { _, frames in
                        measured = frames
                    }
                }
                .allowsHitTesting(false)
            }
        let hosting = NSHostingView(rootView: content)
        let height = max(hosting.fittingSize.height, 30)
        let window = NSWindow(contentRect: NSRect(x: 20, y: 20, width: width, height: height),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.orderOut(nil); window.close() }
        window.contentView = hosting
        hosting.frame = NSRect(x: 0, y: 0, width: width, height: height)
        window.orderFrontRegardless()
        window.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.4))
        window.layoutIfNeeded()

        let views = descendants(of: hosting)
        let segmented = try XCTUnwrap(views.first { $0 is NSSegmentedControl }, "no app-kind selector at \(width) pt")
        let field = try XCTUnwrap(views.compactMap { $0 as? NSTextField }.first(where: \.isEditable),
                                  "no filter field at \(width) pt")
        // SwiftUI's geometry starts at the top; convert it to the AppKit row's coordinates.
        func inHost(_ rect: CGRect) -> CGRect {
            if hosting.isFlipped { return rect }
            return CGRect(x: rect.minX, y: hosting.bounds.height - rect.maxY,
                          width: rect.width, height: rect.height)
        }
        let checkbox = try XCTUnwrap(measured[.attention], "no attention toggle at \(width) pt")
        let frames = Frames(row: hosting.bounds,
                            segmented: segmented.convert(segmented.bounds, to: hosting),
                            field: field.convert(field.bounds, to: hosting),
                            checkbox: inHost(checkbox),
                            reset: measured[.reset].map(inHost))
        print("PROBE filter-bar width=\(width) row=[\(fmt(frames.row))] segmented=[\(fmt(frames.segmented))] "
              + "field=[\(fmt(frames.field))] checkbox=[\(fmt(frames.checkbox))]")
        return frames
    }

    private func assertInsideAndApart(_ f: Frames, width: CGFloat, file: StaticString = #filePath, line: UInt = #line) {
        let row = f.row.insetBy(dx: -0.5, dy: -0.5)
        for (name, frame) in [("App Kind", f.segmented), ("filter field", f.field), ("checkbox", f.checkbox)] {
            XCTAssertTrue(row.contains(frame), "\(name) [\(fmt(frame))] leaves the \(width) pt row", file: file, line: line)
        }
        let pairs = [("App Kind", f.segmented, "filter field", f.field),
                     ("App Kind", f.segmented, "checkbox", f.checkbox),
                     ("filter field", f.field, "checkbox", f.checkbox)]
        for (a, fa, b, fb) in pairs {
            let overlap = fa.insetBy(dx: 0.5, dy: 0.5).intersection(fb.insetBy(dx: 0.5, dy: 0.5))
            XCTAssertTrue(overlap.isNull || overlap.isEmpty,
                          "\(a) overlaps \(b) at \(width) pt by [\(fmt(overlap))]", file: file, line: line)
        }
        XCTAssertGreaterThanOrEqual(f.field.width, FleetViewFilterBar.fieldMinWidth - 1,
                                    "the filter field is squeezed below its minimum at \(width) pt", file: file, line: line)
    }

    func testTheRowFitsTheNarrowestPane() throws {
        assertInsideAndApart(try layOut(width: Self.narrowestRow), width: Self.narrowestRow)
    }

    func testTheRowFitsAWidePane() throws {
        assertInsideAndApart(try layOut(width: Self.wideRow), width: Self.wideRow)
    }

    func testActiveFiltersKeepResetInsideTheNarrowestPane() throws {
        let frames = try layOut(width: Self.narrowestRow, initialFilter: FleetViewFilter(query: "Muster"))
        assertInsideAndApart(frames, width: Self.narrowestRow)
        let reset = try XCTUnwrap(frames.reset)
        XCTAssertTrue(frames.row.insetBy(dx: -0.5, dy: -0.5).contains(reset))
        XCTAssertFalse([frames.segmented, frames.field, frames.checkbox].contains { $0.intersects(reset) })
    }

    /// The view delegates collection to its store and never puts a zero in a pending count cell.
    /// FleetViewStoreTests and FleetViewStoreOrderTests exercise timing, checkout changes, and
    /// the local listing while remote work is pending.
    func test_the_view_delegates_both_refreshes_and_preserves_pending_counts() throws {
        let sourceURL = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Muster/FleetView.swift")
        let source = try String(contentsOf: sourceURL, encoding: .utf8)
        XCTAssertTrue(source.contains(".task(id: store.engineRoot) { await load(force: false) }"))
        XCTAssertTrue(source.contains("Task { await load(force: true) }"))
        XCTAssertTrue(source.contains("await reading.refreshIfOlder(than: Self.visitFreshness, engineRoot: named)"))
        XCTAssertTrue(source.contains("await reading.refresh(engineRoot: named)"))
        XCTAssertFalse(source.contains("FleetViewService.load()"))
        XCTAssertFalse(source.contains("FleetRegistryReader.read("))
        XCTAssertTrue(source.contains("if countsPending {\n                pendingCell(width: 120)"))
    }

    /// The App Kind control is never narrower than its labels, so no segment is cut.
    func testTheAppKindControlGetsItsNaturalWidth() throws {
        let frames = try layOut(width: Self.narrowestRow)
        let natural = NSSegmentedControl(labels: FleetAppKindFilter.allCases.map(\.rawValue),
                                         trackingMode: .selectOne, target: nil, action: nil).intrinsicContentSize.width
        print("PROBE filter-bar natural-segmented=\(natural)")
        XCTAssertGreaterThanOrEqual(frames.segmented.width + 1, natural,
                                    "the App Kind control is narrower than its labels need")
    }
}
