import CryptoKit
import XCTest

/// Exercise the shipping app with no fixture launch flags and no real pairing data.
final class ReleaseWelcomeTests: XCTestCase {
    @MainActor
    func testWelcomePreviewAndLocalCodeCheck() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launch()

        func element(_ id: String) -> XCUIElement {
            app.descendants(matching: .any).matching(identifier: id).firstMatch
        }
        func tap(_ id: String) {
            let control = element(id)
            XCTAssertTrue(control.waitForExistence(timeout: 15), id)
            if !control.isHittable { app.swipeUp() }
            XCTAssertTrue(control.wait(for: \.isHittable, toEqual: true, timeout: 10), id)
            control.tap()
        }
        func capture(_ name: String) {
            let image = XCTAttachment(screenshot: app.screenshot())
            image.name = name
            image.lifetime = .keepAlways
            add(image)
        }

        // A reused simulator may have already dismissed the explanation.
        if !element("onboarding.preview").waitForExistence(timeout: 8) { tap("onboarding.reopen") }
        XCTAssertTrue(element("onboarding.preview").waitForExistence(timeout: 10))
        capture("Welcome")
        // The toolbar can expose the identifier on a wrapper around the button.
        let dismiss = app.buttons["Not Now"].firstMatch
        XCTAssertTrue(dismiss.wait(for: \.isHittable, toEqual: true, timeout: 10))
        dismiss.tap()
        XCTAssertTrue(element("onboarding.preview").waitForNonExistence(timeout: 15),
                      "Not Now closes the welcome screen.")
        capture("Disconnected After Dismissal")
        tap("onboarding.reopen")
        tap("onboarding.preview")
        XCTAssertTrue(element("connection.sample").waitForExistence(timeout: 15))
        capture("Sample Preview")
        tap("preview.end")
        XCTAssertTrue(element("connection.sample").waitForNonExistence(timeout: 15),
                      "Ending the preview removes the sample connection.")
        capture("Disconnected After Preview")
        tap("onboarding.reopen")
        tap("onboarding.pair")
        guard element("pairing.scan").waitForExistence(timeout: 15) else {
            capture("Pairing Navigation Failure")
            XCTFail("The camera option should appear after opening pairing.  Welcome still visible: \(element("onboarding.pair").exists).  Paste field visible: \(element("pairing.input").exists).")
            return
        }
        tap("pairing.input")
        element("pairing.input").typeText("invalid")
        tap("pairing.check")
        XCTAssertTrue(element("pairing.refusal").waitForExistence(timeout: 10))
        XCTAssertFalse(element("pairing.fingerprint").exists)

        let publicKey = P256.Signing.PrivateKey().publicKey.derRepresentation
        let fingerprint = SHA256.hash(data: publicKey).map { String(format: "%02x", $0) }.joined()
        let document = [
            "contract": "muster-pair/1", "hubURL": "https://hub.example.test",
            "ownerKey": publicKey.base64EncodedString().replacingOccurrences(of: "+", with: "-")
                .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: ""),
            "ownerKeyFingerprint": fingerprint, "pairingToken": String(repeating: "t", count: 40)
        ]
        let code = try JSONSerialization.data(withJSONObject: document, options: [.sortedKeys, .withoutEscapingSlashes])
        tap("pairing.input")
        element("pairing.input").typeText(String(decoding: code, as: UTF8.self))
        tap("pairing.check")
        let result = element("pairing.fingerprint")
        XCTAssertTrue(result.waitForExistence(timeout: 10))
        XCTAssertEqual(result.label.filter { !$0.isWhitespace }, fingerprint.uppercased())
        XCTAssertFalse(element("pairing.input").exists)
        capture("Fingerprint Comparison")
        tap("pairing.reset")
        XCTAssertFalse(result.exists)
        app.terminate()
        app.launch()
        XCTAssertTrue(element("onboarding.reopen").waitForExistence(timeout: 20))
        XCTAssertFalse(element("connection.sample").exists)
        XCTAssertFalse(result.exists)
    }
}
