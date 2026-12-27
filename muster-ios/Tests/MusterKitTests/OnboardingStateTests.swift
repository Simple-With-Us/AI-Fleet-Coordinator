import Foundation
import MusterKit
import XCTest

/// The first-run explanation's visibility, checked against a temporary store so no test
/// touches the phone's own preferences.
final class OnboardingStateTests: XCTestCase {

    private func temporaryFlags() -> FileOnboardingFlags {
        FileOnboardingFlags(
            url: FileManager.default.temporaryDirectory
                .appendingPathComponent("MusterOnboarding-\(UUID().uuidString)", isDirectory: true)
                .appendingPathComponent("flags.json")
        )
    }

    func testShowsWhileDisconnectedUntilDismissed() {
        let onboarding = OnboardingState(store: temporaryFlags())
        XCTAssertFalse(onboarding.isDismissed)
        XCTAssertTrue(onboarding.shows(connection: .disconnected))

        onboarding.dismiss()
        XCTAssertTrue(onboarding.isDismissed)
        XCTAssertFalse(onboarding.shows(connection: .disconnected))
    }

    func testStaysHiddenWhileAHostIsShown() {
        let onboarding = OnboardingState(store: temporaryFlags())
        XCTAssertFalse(onboarding.shows(connection: .fixture))
        XCTAssertFalse(onboarding.shows(connection: .reported))
    }

    func testDismissalSurvivesANewStoreOverTheSameFile() {
        let flags = temporaryFlags()
        OnboardingState(store: flags).dismiss()
        // A later launch reads the same file through a new store and a new state.
        let relaunched = OnboardingState(store: FileOnboardingFlags(url: flags.url))
        XCTAssertTrue(relaunched.isDismissed)
        XCTAssertFalse(relaunched.shows(connection: .disconnected))
    }

    func testResetBringsTheExplanationBack() {
        let onboarding = OnboardingState(store: temporaryFlags())
        onboarding.dismiss()
        onboarding.reset()
        XCTAssertFalse(onboarding.isDismissed)
        XCTAssertTrue(onboarding.shows(connection: .disconnected))
    }

    func testAnUnreadableFileShowsTheExplanation() throws {
        let flags = temporaryFlags()
        try FileManager.default.createDirectory(
            at: flags.url.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try Data("not json".utf8).write(to: flags.url)
        let onboarding = OnboardingState(store: flags)
        XCTAssertFalse(onboarding.isDismissed)
        XCTAssertTrue(onboarding.shows(connection: .disconnected))
    }

    func testTheFileStoreKeepsOtherKeys() {
        let flags = temporaryFlags()
        flags.setFlag(true, forKey: "other.flag")
        flags.setFlag(true, forKey: OnboardingState.dismissedKey)
        XCTAssertTrue(flags.flag(forKey: "other.flag"))
        XCTAssertTrue(flags.flag(forKey: OnboardingState.dismissedKey))
        XCTAssertFalse(flags.flag(forKey: "absent.flag"))
    }

    func testThePreferencesStoreKeepsTheFlag() {
        let suite = "MusterIOS.OnboardingTests.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suite) else {
            return XCTFail("Could not make a temporary preferences suite")
        }
        defer { defaults.removePersistentDomain(forName: suite) }

        let onboarding = OnboardingState(store: UserDefaultsOnboardingFlags(defaults: defaults))
        XCTAssertTrue(onboarding.shows(connection: .disconnected))
        onboarding.dismiss()
        XCTAssertTrue(onboarding.isDismissed)
        XCTAssertTrue(
            OnboardingState(store: UserDefaultsOnboardingFlags(defaults: defaults)).isDismissed
        )
    }
}
