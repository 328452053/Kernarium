// SPDX-License-Identifier: GPL-2.0-or-later
import XCTest

/// Home's Virtual machines section in the Simulator preview: it says which
/// virtual machine is in use and which is chosen for the next start, choosing
/// another asks to close and reopen Andarium (and the choice can be taken back),
/// a virtual machine that is in use or chosen cannot be deleted and the menu
/// says why, and the name dialog stays up while the keyboard rises.
/// `-machines`, `-machineInUse` and `-machineNext` state what the preview has.
final class VirtualMachinesUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(inUse: String = "Default", next: String? = nil, machines: String = "Work,Games") -> XCUIApplication {
        let app = XCUIApplication()
        var arguments = previewTestLanguage + ["-screen", "home", "-machines", machines, "-machineInUse", inUse]
        if let next { arguments += ["-machineNext", next] }
        app.launchArguments = arguments
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 20), "Home did not open")
        XCTAssertTrue(app.buttons["home-virtual-machines"].waitForExistence(timeout: 20), "no Virtual machines section")
        return app
    }

    private func row(_ app: XCUIApplication) -> XCUIElement { app.descendants(matching: .any)["home-virtual-machine-in-use"].firstMatch }
    private func nextLine(_ app: XCUIApplication) -> XCUIElement { app.descendants(matching: .any)["home-virtual-machine-next"].firstMatch }

    @MainActor
    private func openMenu(_ app: XCUIApplication) {
        app.buttons["home-virtual-machines"].tap()
        XCTAssertTrue(app.buttons["New virtual machine\u{2026}"].waitForExistence(timeout: 5), "the Switch menu did not open")
    }

    /// The menu's item whose title starts with `name` (a checked option and a disabled item carry more words).
    private func item(_ app: XCUIApplication, _ name: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", name)).firstMatch
    }

    @MainActor
    private func closeMenu(_ app: XCUIApplication) {
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.05, dy: 0.95)).tap()
        XCTAssertTrue(app.buttons["New virtual machine\u{2026}"].waitForNonExistence(timeout: 5))
    }

    @MainActor
    func testTheSectionNamesTheOneInUseAndHasNoChoicePending() {
        let app = launch()
        XCTAssertTrue(app.staticTexts["Default"].exists, "the ordinary virtual machine is not named")
        XCTAssertTrue(app.staticTexts["In use"].exists)
        XCTAssertFalse(nextLine(app).exists, "a next start is shown where none differs")
        XCTAssertTrue(row(app).label.contains("Default") && row(app).label.contains("In use"), row(app).label)
        XCTAssertTrue(
            app.staticTexts["Each virtual machine has its own apps, accounts and files."].exists,
            "the section does not say what a virtual machine has of its own")
    }

    @MainActor
    func testChoosingAnotherAsksToReopenNamingBothAndTheRowShowsTheChoice() {
        let app = launch()
        openMenu(app)
        item(app, "Work").tap()
        let alert = app.alerts["Close and reopen Andarium"]
        XCTAssertTrue(alert.waitForExistence(timeout: 5), "choosing another says nothing")
        XCTAssertTrue(alert.staticTexts.containing(NSPredicate(format: "label CONTAINS 'Work' AND label CONTAINS 'Default'")).firstMatch.exists, alert.debugDescription)
        // Nothing ends the application: only OK is offered.
        XCTAssertEqual(alert.buttons.count, 1)
        alert.buttons["OK"].tap()
        XCTAssertTrue(alert.waitForNonExistence(timeout: 5))
        XCTAssertEqual(app.state, .runningForeground)
        XCTAssertTrue(nextLine(app).waitForExistence(timeout: 5))
        XCTAssertEqual(nextLine(app).label, "Next start: Work")
        XCTAssertTrue(row(app).label.contains("Next start: Work"), row(app).label)
        XCTAssertTrue(app.staticTexts["Close and reopen Andarium to start Work."].exists)
    }

    @MainActor
    func testChoosingTheOneInUseAgainTakesTheChoiceBackWithoutADialog() {
        let app = launch(next: "Work")
        XCTAssertEqual(nextLine(app).label, "Next start: Work")
        openMenu(app)
        item(app, "Default").tap()
        XCTAssertFalse(app.alerts.firstMatch.waitForExistence(timeout: 2), "taking the choice back asked something")
        XCTAssertTrue(nextLine(app).waitForNonExistence(timeout: 5))
        XCTAssertFalse(row(app).label.contains("Next start"))
    }

    @MainActor
    func testTheMenuGivesTheReasonARowCannotBeDeleted() {
        let app = launch(inUse: "Work", next: "Games", machines: "Work,Games,Music")
        openMenu(app)
        item(app, "Delete").tap()
        let work = item(app, "Work")
        let games = item(app, "Games")
        XCTAssertTrue(work.waitForExistence(timeout: 5))
        XCTAssertTrue(work.label.contains("In use"), "the one in use does not say why: \(work.label)")
        XCTAssertFalse(work.isEnabled)
        XCTAssertTrue(games.label.contains("Chosen for next start"), "the one chosen does not say why: \(games.label)")
        XCTAssertFalse(games.isEnabled)
        let music = item(app, "Music")
        XCTAssertTrue(music.isEnabled && !music.label.contains("In use") && !music.label.contains("Chosen"))
    }

    @MainActor
    func testADeleteAsksAndSaysItsSnapshotsGoToo() {
        let app = launch(machines: "Work")
        openMenu(app)
        item(app, "Delete").tap()
        item(app, "Work").tap()
        let alert = app.alerts.firstMatch
        XCTAssertTrue(alert.waitForExistence(timeout: 5))
        XCTAssertTrue(alert.label.contains("Work"), alert.label)
        XCTAssertTrue(alert.staticTexts["All its data and its snapshots are deleted. This can\u{2019}t be undone."].exists)
        alert.buttons["Cancel"].tap()
        XCTAssertTrue(alert.waitForNonExistence(timeout: 5))
        XCTAssertTrue(app.buttons["home-virtual-machines"].exists, "the machine is deleted after Cancel")
        // Confirmed, it goes: the Delete item is no longer in the menu.
        openMenu(app)
        item(app, "Delete").tap()
        item(app, "Work").tap()
        XCTAssertTrue(alert.waitForExistence(timeout: 5))
        alert.buttons["Delete"].tap()
        XCTAssertTrue(alert.waitForNonExistence(timeout: 5))
        let deadline = Date().addingTimeInterval(10)
        var gone = false
        while Date() < deadline, !gone {
            openMenu(app)
            gone = !item(app, "Delete").exists
            closeMenu(app)
        }
        XCTAssertTrue(gone, "the deleted virtual machine is still offered")
    }

    /// Waits for `element` to stop moving: a dialog slides up as the keyboard rises, and a tap goes to where the
    /// button was when it was looked up.
    private func waitUntilStill(_ element: XCUIElement) {
        var last = element.frame
        var calm = 0
        let deadline = Date().addingTimeInterval(10)
        while calm < 3, Date() < deadline {
            Thread.sleep(forTimeInterval: 0.3)
            let now = element.frame
            calm = now == last ? calm + 1 : 0
            last = now
        }
    }

    @MainActor
    private func openNewDialog(_ app: XCUIApplication) -> XCUIElement {
        openMenu(app)
        app.buttons["New virtual machine\u{2026}"].tap()
        let alert = app.alerts["New virtual machine"]
        XCTAssertTrue(alert.waitForExistence(timeout: 5), "no name dialog")
        return alert
    }

    @MainActor
    func testTheNameDialogHoldsOnWhileTheKeyboardRisesAndCreateWaitsForAName() {
        let app = launch()
        let alert = openNewDialog(app)
        XCTAssertFalse(alert.buttons["Create"].isEnabled, "Create is on for an empty name")
        let field = alert.textFields.firstMatch
        field.tap()
        // Home lays itself out again while the keyboard is up; the dialog stays.
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "no keyboard rose")
        sleep(2)
        XCTAssertTrue(alert.exists, "the dialog went away when the keyboard rose")
        field.typeText("Music")
        sleep(1)
        XCTAssertTrue(alert.exists)
        XCTAssertTrue(alert.buttons["Create"].isEnabled)
        waitUntilStill(alert)
        alert.buttons["Create"].tap()
        XCTAssertTrue(alert.waitForNonExistence(timeout: 5))
        // The new one is offered; making one does not ask to reopen.
        XCTAssertFalse(app.alerts.firstMatch.exists)
        openMenu(app)
        XCTAssertTrue(item(app, "Music").exists)
        closeMenu(app)
    }

    @MainActor
    func testCreateIsOffForANameTooLongAndATakenNameIsRefusedWithItsReasonAndKept() {
        let app = launch()
        var alert = openNewDialog(app)
        var field = alert.textFields.firstMatch
        field.tap()
        // The dialog states the limit from the start (its message cannot change while it is up).
        XCTAssertTrue(alert.staticTexts["A name can have up to 24 characters."].exists, alert.debugDescription)
        field.typeText("abcdefghijklmnopqrstuvwx")
        XCTAssertTrue(alert.buttons["Create"].isEnabled, "24 characters are refused")
        field.typeText("yz")
        XCTAssertFalse(alert.buttons["Create"].isEnabled, "26 characters are accepted")
        XCTAssertEqual(field.value as? String, "abcdefghijklmnopqrstuvwxyz", "the field shows something else than was typed")
        waitUntilStill(alert)
        alert.buttons["Cancel"].tap()
        XCTAssertTrue(alert.waitForNonExistence(timeout: 5))

        alert = openNewDialog(app)
        field = alert.textFields.firstMatch
        XCTAssertEqual(field.value as? String, "Name", "a cancelled name came back")
        field.tap()
        field.typeText("work")
        XCTAssertTrue(alert.buttons["Create"].isEnabled)
        waitUntilStill(alert)
        alert.buttons["Create"].tap()
        let refusal = app.alerts["The virtual machine could not be created"]
        XCTAssertTrue(refusal.waitForExistence(timeout: 5), "a taken name is made or refused without a word")
        XCTAssertTrue(
            refusal.staticTexts["A virtual machine with that name already exists."].exists, refusal.debugDescription)
        refusal.buttons["OK"].tap()
        XCTAssertTrue(refusal.waitForNonExistence(timeout: 5))
        // The name is still in the field of the next dialog.
        alert = openNewDialog(app)
        XCTAssertEqual(alert.textFields.firstMatch.value as? String, "work", "the name was thrown away")
        waitUntilStill(alert)
        alert.buttons["Cancel"].tap()
    }

    @MainActor
    func testStartIsInViewTogetherWithTheRowsLinesWithoutScrolling() {
        let app = launch(inUse: "Work", next: "Games")
        let start = app.buttons["home-start"]
        XCTAssertTrue(start.waitForExistence(timeout: 10))
        let window = app.windows.firstMatch.frame
        for element in [start, row(app), nextLine(app)] {
            XCTAssertTrue(element.isHittable, "\(element.identifier) is not in view")
            XCTAssertTrue(window.contains(element.frame), "\(element.identifier) \(element.frame) is outside \(window)")
        }
        XCTAssertLessThan(row(app).frame.maxY, start.frame.minY, "the row runs under Start")
    }
}
