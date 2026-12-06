// SPDX-License-Identifier: GPL-2.0-or-later
import XCTest

/// The Simulator preview with the engine of its mock run (`-runEngine jit` or
/// `gadgets`): the statistics capsule and Settings' CPU row say, in words, that
/// the session runs on JIT or without it, and say nothing where the run's
/// engine is not known (a build with no JIT). The Simulator has no VoiceOver:
/// the words are read from the accessibility tree.
final class JitRunMarkUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(_ screen: String, engine: String?) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = previewTestLanguage + ["-screen", screen, "-statsReadings", "10"]
            + (engine.map { ["-runEngine", $0] } ?? [])
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 20), "\(screen) did not open")
        return app
    }

    /// The elements whose label begins with `prefix`.
    private func elements(in app: XCUIApplication, labelled prefix: String) -> XCUIElementQuery {
        app.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH %@", prefix))
    }

    /// The elements whose label holds `text` anywhere.
    private func elements(in app: XCUIApplication, containing text: String) -> XCUIElementQuery {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text))
    }

    @MainActor
    func testTheCapsuleSaysItIsOnJitBeforeItsFigures() {
        let app = launch("session-stats", engine: "jit")
        XCTAssertTrue(
            elements(in: app, labelled: "on JIT, CPU").firstMatch.waitForExistence(timeout: 20),
            "the capsule does not say the session is on JIT")
        XCTAssertFalse(elements(in: app, containing: "without JIT").firstMatch.exists)
    }

    @MainActor
    func testTheCapsuleSaysItIsWithoutJitBeforeItsFigures() {
        let app = launch("session-stats", engine: "gadgets")
        XCTAssertTrue(
            elements(in: app, labelled: "without JIT, CPU").firstMatch.waitForExistence(timeout: 20),
            "the capsule does not say the session is without JIT")
    }

    @MainActor
    func testTheCapsuleSaysNothingOfTheEngineWhereNoneIsKnown() {
        let app = launch("session-stats", engine: nil)
        XCTAssertTrue(
            elements(in: app, labelled: "CPU").firstMatch.waitForExistence(timeout: 20), "the capsule is not up")
        XCTAssertEqual(elements(in: app, containing: "JIT").count, 0, "the capsule says something of JIT")
    }

    @MainActor
    func testTheRecoveryCapsuleSaysItsEngineToo() {
        let on = launch("recovery-stats", engine: "jit")
        XCTAssertTrue(
            elements(in: on, labelled: "on JIT, CPU").firstMatch.waitForExistence(timeout: 20),
            "the recovery capsule does not say the session is on JIT")
        let off = launch("recovery-stats", engine: "gadgets")
        XCTAssertTrue(
            elements(in: off, labelled: "without JIT, CPU").firstMatch.waitForExistence(timeout: 20),
            "the recovery capsule does not say the session is without JIT")
    }

    @MainActor
    func testSettingsCpuRowSaysItIsOnJit() {
        let app = launch("settings-stats", engine: "jit")
        XCTAssertTrue(
            elements(in: app, containing: "on JIT").firstMatch.waitForExistence(timeout: 20),
            "Settings' CPU row does not say the session is on JIT")
        XCTAssertFalse(elements(in: app, containing: "without JIT").firstMatch.exists)
    }

    @MainActor
    func testSettingsCpuRowSaysItIsWithoutJit() {
        let app = launch("settings-stats", engine: "gadgets")
        XCTAssertTrue(
            elements(in: app, containing: "without JIT").firstMatch.waitForExistence(timeout: 20),
            "Settings' CPU row does not say the session is without JIT")
    }

    @MainActor
    func testSettingsCpuRowSaysNothingOfTheEngineWhereNoneIsKnown() {
        let app = launch("settings-stats", engine: nil)
        XCTAssertTrue(
            elements(in: app, labelled: "CPU").firstMatch.waitForExistence(timeout: 20), "Settings' CPU row is not up")
        XCTAssertEqual(elements(in: app, containing: "JIT").count, 0, "Settings says something of JIT")
    }
}
