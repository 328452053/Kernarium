// SPDX-License-Identifier: GPL-2.0-or-later
import XCTest

/// The virtual machines of Home (a row under Snapshots) and of the first-launch
/// screen (a section of its own) in the Simulator preview: the row says which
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
        XCTAssertTrue(app.staticTexts["Close and reopen Andarium to start “Work”."].exists)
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

    /// On Home the row is the Virtual machine section's: it follows Snapshots with no heading of its own,
    /// its button is as wide as the section's others and its notes are beneath. With two names of the
    /// greatest length and a choice pending (the gate runs this on the iPhone SE, 3rd generation) every
    /// line stays between Snapshots above and the notes below, and above Start. (On Home the row's
    /// element is only as large as what it holds, so the lines are measured against those neighbours.)
    @MainActor
    func testOnHomeTheRowFollowsSnapshotsInTheVirtualMachineSection() {
        let app = launch(
            inUse: Self.longName, next: Self.otherLongName, machines: "\(Self.longName),\(Self.otherLongName),Work")
        let snapshots = app.buttons["home-snapshots-manage"]
        let button = app.buttons["home-virtual-machines"]
        XCTAssertTrue(snapshots.waitForExistence(timeout: 10))
        XCTAssertFalse(app.staticTexts["Virtual machines"].exists, "the row has a heading of its own")
        XCTAssertEqual(button.frame.width, snapshots.frame.width, accuracy: 0.5, "the button is not the section's width")
        XCTAssertEqual(button.frame.maxX, snapshots.frame.maxX, accuracy: 0.5, "the button is not on the section's edge")
        let note = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Close and reopen Andarium to start'"))
            .firstMatch
        XCTAssertTrue(note.exists, "no note beneath the section")
        let start = app.buttons["home-start"]
        for id in ["home-virtual-machine-name", "home-virtual-machine-state", "home-virtual-machine-next", "home-virtual-machines"] {
            let line = element(app, id).frame
            XCTAssertGreaterThan(line.height, 8, "\(id) has no height")
            XCTAssertGreaterThan(line.minY, snapshots.frame.maxY, "\(id) \(line) is not below Snapshots")
            XCTAssertLessThan(line.maxY, note.frame.minY, "\(id) \(line) runs into the notes at \(note.frame)")
            XCTAssertLessThan(line.maxY, start.frame.minY, "\(id) \(line) runs under Start")
        }
        let name = element(app, "home-virtual-machine-name").frame
        XCTAssertLessThan(name.minY - snapshots.frame.maxY, 40, "something is between Snapshots and the row")
    }

    // MARK: The first-launch screen

    /// Two names of the greatest length, so that the row has all its lines: the name in use over
    /// two lines, "In use", and "Next start: ..." over two more.
    private static let longName = "Weekend games and tests!"
    private static let otherLongName = "Another long name here!"

    private static let languages: [[String]] = [
        ["en", "en_US"], ["zh-Hans", "zh_CN"], ["zh-Hant", "zh_TW"], ["ja", "ja_JP"], ["es", "es_ES"],
    ]

    @MainActor
    private func launchWelcome(
        language: [String] = ["en", "en_US"], machines: String? = nil, inUse: String? = nil, next: String? = nil
    ) -> XCUIApplication {
        let app = XCUIApplication()
        var arguments = ["-AppleLanguages", "(\(language[0]))", "-AppleLocale", language[1], "-screen", "welcome"]
        if let machines { arguments += ["-machines", machines] }
        if let inUse { arguments += ["-machineInUse", inUse] }
        if let next { arguments += ["-machineNext", next] }
        app.launchArguments = arguments
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 20), "the welcome screen did not open")
        return app
    }

    private func overlap(_ a: CGRect, _ b: CGRect) -> Bool {
        let both = a.intersection(b)
        return !both.isNull && both.width > 1 && both.height > 1
    }

    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement {
        app.descendants(matching: .any)[identifier].firstMatch
    }

    /// The first-launch screen is the way back from a virtual machine with no guest, and shows the
    /// Virtual machines section under Set Up. With a long name in use and another chosen the row has
    /// five lines; on the smallest iPhone (the gate runs this on the iPhone SE, 3rd generation) the
    /// column used to shrink the card under its lines, which then drew over the heading and the notes
    /// around it. Every line stays in the card, nothing of the card overlaps the text around it, and no
    /// two texts of the screen overlap, in each language.
    @MainActor
    func testTheWelcomeScreensRowKeepsItsLinesInItsCardWithALongNameAndAChoicePending() {
        let inside = [
            "home-virtual-machine-name", "home-virtual-machine-state", "home-virtual-machine-next", "home-virtual-machines",
        ]
        for language in Self.languages {
            let app = launchWelcome(
                language: language, machines: "\(Self.longName),\(Self.otherLongName),Work",
                inUse: Self.longName, next: Self.otherLongName)
            let card = element(app, "home-virtual-machines-card")
            XCTAssertTrue(card.waitForExistence(timeout: 20), "\(language[0]): no card")
            let lines = inside.map { (id: $0, element: element(app, $0)) }
            for line in lines {
                XCTAssertTrue(line.element.exists, "\(language[0]): \(line.id) is not on the screen")
                XCTAssertGreaterThan(line.element.frame.height, 8, "\(language[0]): \(line.id) has no height")
                XCTAssertTrue(
                    card.frame.insetBy(dx: -1, dy: -1).contains(line.element.frame),
                    "\(language[0]): \(line.id) \(line.element.frame) is outside its card \(card.frame)")
            }
            // What is around the card: the heading, the notes, Set Up and the rest of the screen (not
            // what the card holds, such as the word on its Switch button).
            let own = Set(inside)
            let others = app.staticTexts.allElementsBoundByIndex + app.buttons.allElementsBoundByIndex
            let around = others.filter {
                $0.frame.width > 1 && $0.frame.height > 1 && !own.contains($0.identifier)
                    && !card.frame.insetBy(dx: -1, dy: -1).contains($0.frame)
            }
            XCTAssertGreaterThan(around.count, 3, "\(language[0]): the screen is missing its texts")
            for other in around {
                XCTAssertFalse(
                    overlap(card.frame, other.frame),
                    "\(language[0]): the card \(card.frame) overlaps \(other.label) \(other.frame)")
            }
            let texts = app.staticTexts.allElementsBoundByIndex.filter { $0.frame.width > 1 && $0.frame.height > 1 }
            for (index, first) in texts.enumerated() {
                for second in texts[(index + 1)...] {
                    XCTAssertFalse(
                        overlap(first.frame, second.frame),
                        "\(language[0]): \(first.label) \(first.frame) overlaps \(second.label) \(second.frame)")
                }
            }
            app.terminate()
        }
    }

    /// Without the section (a harness's launch, and main's own welcome screen) the column fits and keeps
    /// its place: everything on the screen, in order, and nothing to scroll.
    @MainActor
    func testTheWelcomeScreenWithoutTheSectionFitsAndKeepsItsPlace() {
        let app = launchWelcome()
        let setUp = app.buttons["Set up virtual machine"]
        XCTAssertTrue(setUp.waitForExistence(timeout: 20))
        XCTAssertFalse(element(app, "home-virtual-machines-card").exists)
        let window = app.windows.firstMatch.frame
        let title = app.staticTexts["No virtual machine yet"]
        let free = app.staticTexts.containing(NSPredicate(format: "label CONTAINS 'free on this'")).firstMatch
        for item in [title, setUp, free] {
            XCTAssertTrue(item.isHittable, "\(item.label) is not in view")
            XCTAssertTrue(window.contains(item.frame), "\(item.label) \(item.frame) is outside \(window)")
        }
        XCTAssertLessThan(title.frame.maxY, setUp.frame.minY)
        XCTAssertLessThan(setUp.frame.maxY, free.frame.minY)
    }

    /// The section passes Apple's audit for element descriptions and traits, on Home and on the
    /// first-launch screen, with a choice pending (the screens the audit of `AccessibilityUITests` lists
    /// carry no section).
    @MainActor
    func testTheSectionPassesTheDescriptionAndTraitAudit() throws {
        for screen in ["home", "welcome"] {
            let app = XCUIApplication()
            app.launchArguments = previewTestLanguage + [
                "-screen", screen, "-machines", "Work,Games", "-machineInUse", "Work", "-machineNext", "Games",
            ]
            app.launch()
            XCTAssertTrue(app.wait(for: .runningForeground, timeout: 20))
            XCTAssertTrue(app.buttons["home-virtual-machines"].waitForExistence(timeout: 20), "\(screen): no section")
            try app.performAccessibilityAudit(for: [.sufficientElementDescription, .trait]) { issue in
                let element = issue.element.map { "\($0.label) (\($0.identifier))" } ?? "no element"
                XCTFail("\(screen): \(issue.compactDescription): \(element)")
                return true
            }
            app.terminate()
        }
    }
}
