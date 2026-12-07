// SPDX-License-Identifier: GPL-2.0-or-later
import XCTest

/// Home's Display row and sheet in the Simulator preview, whose own probe reads the window: what the sheet lists
/// for a screen area is checked against what Home states once the area is saved (the application's own target
/// checks the accessibility tree too, in `DisplaySheetTests`). The screen area is on every device that has a
/// housing, a strip or corners to gain from, whether or not the mock system carries the display edges helper
/// (`-displayEdges 1`); only an iPhone with a home button has none.
final class DisplayUITests: XCTestCase {
    private static let homeButtonPhone = "iPhone14,6"

    override func setUp() {
        continueAfterFailure = false
    }

    private var model: String {
        ProcessInfo.processInfo.environment["SIMULATOR_MODEL_IDENTIFIER"] ?? ""
    }

    private var hasHousing: Bool {
        // An iPhone, and the Duo's cover (the sheet of the Duo's inner display is the one without).
        model.hasPrefix("iPhone")
    }

    /// Home, once it is up: the Display row's Change button is on the screen.
    @MainActor
    private func launchHome(_ extra: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = previewTestLanguage + ["-screen", "home"] + extra
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 20), "Home did not open")
        XCTAssertTrue(app.buttons["home-display-change"].waitForExistence(timeout: 20), "Home has no Display row")
        return app
    }

    @MainActor
    private func openSheet(_ app: XCUIApplication) {
        // A touch in the first moments after the launch is lost: the preview is still putting its state in place.
        Thread.sleep(forTimeInterval: 2)
        app.buttons["home-display-change"].tap()
        XCTAssertTrue(app.buttons["display-save"].waitForExistence(timeout: 10), "Change did not open the sheet")
    }

    /// The pixels of the resolution ticked in the sheet, "804 by 1748".
    @MainActor
    private func tickedPixels(in app: XCUIApplication) -> String {
        let rows = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "resolution-choice-"))
        let ticked = rows.allElementsBoundByIndex.first { $0.isSelected }
        XCTAssertNotNil(ticked, "no resolution is ticked")
        return String(ticked?.label.prefix { $0 != "," } ?? "")
    }

    @MainActor
    private func assertRowSays(_ words: String, in app: XCUIApplication) {
        let row = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", words)).firstMatch
        let said = app.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH %@", "Display, "))
        XCTAssertTrue(
            row.waitForExistence(timeout: 10),
            "the row does not say \(words): \(said.allElementsBoundByIndex.map(\.label))")
    }

    @MainActor
    func testTheRowStandsBetweenSystemAndStorageWithAndWithoutTheHelper() {
        for extra in [[], ["-displayEdges", "1"]] {
            let app = launchHome(extra)
            let button = app.buttons["home-display-change"]
            XCTAssertEqual(button.label, "Change display settings")
            XCTAssertTrue(button.isHittable, "Change is not on the screen")
            XCTAssertGreaterThan(button.frame.minY, app.buttons["home-system-edit"].frame.minY, "the row is above CPU")
            let storage = app.buttons["home-storage-resize"]
            if storage.exists { XCTAssertLessThan(button.frame.minY, storage.frame.minY, "the row is below Storage") }
            app.terminate()
        }
    }

    @MainActor
    func testAPhoneWithAHomeButtonHasNoScreenAreaInTheSheet() throws {
        try XCTSkipUnless(model == Self.homeButtonPhone, "only a phone without a strip has no screen area")
        let app = launchHome(["-displayEdges", "1"])
        openSheet(app)
        XCTAssertFalse(app.buttons["screen-area-choice-safeArea"].exists, "a home-button phone has the choice")
        XCTAssertTrue(app.buttons["resolution-choice-0"].exists, "the sheet lists no resolution")
    }

    /// The default is "Whole screen"; the sheet picks the safe area, lists other pixels for it, and Save states in
    /// the row the area with the very pixels the sheet listed.
    @MainActor
    func testSaveStatesTheAreaWithThePixelsTheSheetListedForIt() throws {
        try XCTSkipIf(model == Self.homeButtonPhone || model.isEmpty, "a phone with a home button has no screen area")
        let app = launchHome(["-displayEdges", "1"])
        openSheet(app)
        let safe = app.buttons["screen-area-choice-safeArea"]
        XCTAssertTrue(safe.waitForExistence(timeout: 10), "the sheet lists no safe area")
        let whole = app.buttons["screen-area-choice-whole"]
        XCTAssertTrue(whole.exists, "the sheet lists no whole screen")
        XCTAssertEqual(app.buttons["screen-area-choice-bottom"].exists, hasHousing, "the middle choice is for a housing")
        // Nothing to save until something is picked.
        let save = app.buttons["display-save"]
        XCTAssertFalse(save.isEnabled, "Save is on before a choice")
        let wholePixels = tickedPixels(in: app)
        safe.tap()
        XCTAssertTrue(save.isEnabled, "Save is off after a choice")
        let safePixels = tickedPixels(in: app)
        XCTAssertNotEqual(safePixels, wholePixels, "the safe area is another size")
        save.tap()
        assertRowSays("Display, \(safePixels), Safe area", in: app)
        // And back to the whole screen.
        openSheet(app)
        XCTAssertEqual(tickedPixels(in: app), safePixels, "the sheet opens on the pixels the row states")
        whole.tap()
        XCTAssertEqual(tickedPixels(in: app), wholePixels, "the whole screen's pixels again")
        save.tap()
        assertRowSays("Display, \(wholePixels), Whole screen", in: app)
    }

    /// A release without the helper dims the whole screen of a display with a housing and says why.
    @MainActor
    func testTheWholeScreenOfADisplayWithAHousingNeedsTheHelper() throws {
        try XCTSkipUnless(hasHousing && model != Self.homeButtonPhone, "only a display with a housing dims it")
        let app = launchHome()
        openSheet(app)
        let whole = app.buttons["screen-area-choice-whole"]
        XCTAssertTrue(whole.waitForExistence(timeout: 10))
        XCTAssertFalse(whole.isEnabled, "the whole screen can be picked without the helper")
        XCTAssertTrue(whole.label.contains("Needs a newer Android version."), whole.label)
        app.terminate()
        let withHelper = launchHome(["-displayEdges", "1"])
        openSheet(withHelper)
        XCTAssertTrue(withHelper.buttons["screen-area-choice-whole"].waitForExistence(timeout: 10))
        XCTAssertTrue(withHelper.buttons["screen-area-choice-whole"].isEnabled)
    }
}
