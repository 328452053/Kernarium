// SPDX-License-Identifier: GPL-2.0-or-later
import XCTest

/// The failure screen of a start the host refused for memory, in the Simulator preview: where the
/// installation was signed without a capability its memory needs (`-entitlements`), the screen takes the
/// Home card's title, says to install again, offers How to fix and names the capability in its report;
/// where nothing is missing, or the end is not a memory refusal, it says what it always said. `-screen`
/// names a screen of `AppEntry`.
final class FailedStartUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(_ screen: String, _ arguments: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = previewTestLanguage + ["-screen", screen] + arguments
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 20), "\(screen) did not open")
        return app
    }

    private func text(_ app: XCUIApplication, containing words: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", words)).firstMatch
    }

    private func howToFix(_ app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any)["end-entitlement-fix"].firstMatch
    }

    @MainActor
    func testAStartWithNoRoomNamesTheCapabilityAndOffersHowToFix() {
        let app = launch("failed-no-room")
        XCTAssertTrue(app.staticTexts["Installed without Increased Memory Limit"].waitForExistence(timeout: 20))
        XCTAssertTrue(
            app.staticTexts["The virtual machine couldn’t get enough memory to start. See How to fix to install Andarium again with this capability."]
                .exists)
        XCTAssertTrue(howToFix(app).exists, "no How to fix")
        XCTAssertTrue(app.buttons["How to fix"].exists)
        XCTAssertTrue(app.buttons["Copy report"].exists)
        // The report names the capability, and no longer says the device has no room.
        XCTAssertTrue(text(app, containing: "installed without Increased Memory Limit").exists)
        XCTAssertFalse(text(app, containing: "no room").exists, "the report still blames the device")
        XCTAssertFalse(app.staticTexts["The virtual machine could not start"].exists)
    }

    @MainActor
    func testExtendedVirtualAddressingIsNamedWhereThatIsWhatIsMissing() {
        let app = launch("failed-no-room", ["-entitlements", "eva"])
        XCTAssertTrue(app.staticTexts["Installed without Extended Virtual Addressing"].waitForExistence(timeout: 20))
        XCTAssertTrue(howToFix(app).exists)
        XCTAssertTrue(text(app, containing: "installed without Extended Virtual Addressing").exists)
    }

    @MainActor
    func testWithNothingMissingTheScreenSaysWhatItAlwaysSaid() {
        let app = launch("failed-no-room", ["-entitlements", "none"])
        XCTAssertTrue(app.staticTexts["The virtual machine could not start"].waitForExistence(timeout: 20))
        XCTAssertTrue(app.staticTexts["To start it again, close Andarium in the App Switcher and open it again."].exists)
        XCTAssertFalse(howToFix(app).exists, "How to fix with nothing missing")
        XCTAssertTrue(
            text(app, containing: "this device has no room for the virtual machine’s memory").exists,
            "the report's reason changed")
    }

    @MainActor
    func testARefusedSizeOffersInstallingAgainAndLoweringTheMemory() {
        let app = launch("failed-memory", ["-entitlements", "iml"])
        XCTAssertTrue(app.staticTexts["Installed without Increased Memory Limit"].waitForExistence(timeout: 20))
        XCTAssertTrue(text(app, containing: "See How to fix to install Andarium again with this capability. Or close Andarium").exists)
        XCTAssertTrue(text(app, containing: "lower memory with Edit under Virtual machine").exists)
        // The figure keeps its unit: a no-break space joins 2.5 and GiB, as on the Home card.
        XCTAssertTrue(text(app, containing: "couldn’t get 2.5\u{00A0}GiB of memory").exists, "the size can split across lines")
        XCTAssertTrue(howToFix(app).exists)
    }

    @MainActor
    func testARefusedSizeWithNothingMissingKeepsItsWords() {
        let app = launch("failed-memory")
        XCTAssertTrue(app.staticTexts["The virtual machine could not start"].waitForExistence(timeout: 20))
        XCTAssertTrue(text(app, containing: "This device couldn’t give it").exists)
        XCTAssertFalse(howToFix(app).exists)
    }

    /// The screens the installation's words and button change pass the audit the other screens pass
    /// (`AccessibilityUITests`): element descriptions and traits.
    @MainActor
    func testTheScreensWithTheButtonPassTheAccessibilityAudit() throws {
        for (screen, arguments) in [
            ("failed-no-room", [String]()), ("failed-no-room", ["-entitlements", "eva"]),
            ("failed-memory", ["-entitlements", "iml"]),
        ] {
            let app = launch(screen, arguments)
            XCTAssertTrue(howToFix(app).waitForExistence(timeout: 20), "\(screen) \(arguments)")
            try app.performAccessibilityAudit(for: [.sufficientElementDescription, .trait]) { issue in
                let element = issue.element.map { "\($0.label) (\($0.identifier))" } ?? "no element"
                XCTFail("\(screen) \(arguments): \(issue.compactDescription): \(element)")
                return true
            }
            app.terminate()
        }
    }

    @MainActor
    func testAnotherEndOffersNoButtonWhateverTheInstallationLacks() {
        for screen in ["failed", "stopped"] {
            let app = launch(screen, ["-entitlements", "iml"])
            XCTAssertTrue(app.buttons["Copy report"].waitForExistence(timeout: 20), screen)
            XCTAssertFalse(howToFix(app).exists, "\(screen) offers How to fix")
            XCTAssertFalse(app.staticTexts["Installed without Increased Memory Limit"].exists, screen)
            app.terminate()
        }
    }
}
