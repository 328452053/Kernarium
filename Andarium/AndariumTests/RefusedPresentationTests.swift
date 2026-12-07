// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import Foundation
import SwiftUI
import Testing
import UIKit

@testable import Andarium

/// UIKit refuses a presentation asked for while another is coming, going or
/// up, and SwiftUI does not ask again. Whatever was refused, the model and the
/// screen agree again: an alert that stands gets shown, and no flag of a sheet
/// or a question stays set with nothing on screen.
@Suite(.serialized)
@MainActor
struct RefusedPresentationTests {
    private static let notice = "Notice"
    private static let stopTitle = "Stop the virtual machine?"

    private let host = HostDevice(
        name: "iPhone", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]), freeStorageBytes: 40_000_000_000)

    private struct Rig {
        let model: AppModel
        let lease: HostWindow.Lease
        let root: UIViewController

        /// What the window presents, from the root up.
        @MainActor var presented: [UIViewController] {
            Array(sequence(first: root, next: \.presentedViewController).dropFirst())
        }
        @MainActor var alert: UIAlertController? { presented.last as? UIAlertController }
        @MainActor var share: UIActivityViewController? { presented.last as? UIActivityViewController }
        @MainActor var sheetIsUp: Bool {
            presented.contains { !($0 is UIAlertController) && !($0 is UIActivityViewController) && !$0.isBeingDismissed }
        }
        /// Nothing stands in the model and nothing is on screen.
        @MainActor var clean: Bool {
            model.alert == nil && model.legacyInstallQuestion == nil && !model.askingToTurnOffHeatLimit
                && !model.confirmingStop && !model.shareSheetUp && presented.isEmpty
        }
    }

    private func onScreen(_ phase: Phase = .running(.normal), _ body: (Rig) async throws -> Void) async throws {
        let system = SystemInfo(
            version: "17", release: "r2", kernel: "Linux 6.18", architecture: "arm64, 4 KiB pages", appVersion: "1")
        let model = AppModel(
            guest: Guest.fresh(on: host), host: host, system: system, capabilities: .device, createRequirementBytes: 1)
        model.launchApplied = true
        model.driver = StubDriver(plan: .normal)
        model.phase = phase
        // The side keys' tip would be a presentation of its own.
        model.session.sideKeysOpen = true
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let controller = AndariumHostingController(
            rootView: RootView(entry: AppEntry(overrides: LaunchOverrides())).environment(model), model: model)
        lease.window.rootViewController = controller
        try await Task.sleep(for: .milliseconds(700))
        let rig = Rig(model: model, lease: lease, root: controller)
        try await body(rig)
        model.alert = nil
        controller.dismiss(animated: false)
        try await Task.sleep(for: .milliseconds(400))
    }

    private func eventually(seconds: Double = 8, _ condition: () -> Bool) async -> Bool {
        let deadline = ContinuousClock.now + .seconds(seconds)
        while ContinuousClock.now < deadline {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(50))
        }
        return condition()
    }

    private func control(labelled label: String, in view: UIView) -> UIView? {
        if view.accessibilityLabel == label, view.isAccessibilityElement || view is UIControl { return view }
        for sub in view.subviews { if let found = control(labelled: label, in: sub) { return found } }
        return nil
    }

    /// The person's tap on the alert's OK or Cancel: the button's own action,
    /// the only thing besides the guest that puts an alert away.
    private func tap(_ alert: UIAlertController) async -> Bool {
        guard let action = alert.actions.first(where: { $0.title == "OK" || $0.title == "Cancel" }),
              let title = action.title,
              await eventually(seconds: 3, { control(labelled: title, in: alert.view) != nil }) else { return false }
        var candidate = control(labelled: title, in: alert.view)
        while let view = candidate {
            if view.accessibilityActivate() { return true }
            guard #unavailable(iOS 27.0) else { return false }
            candidate = view.superview
        }
        guard let handler = action.value(forKey: "handler") as AnyObject? else { return false }
        unsafeBitCast(handler, to: (@convention(block) (UIAlertAction) -> Void).self)(action)
        return true
    }

    /// The person answers every alert that comes, and closes a share sheet,
    /// until the model and the screen are both empty. Returns the titles of
    /// the alerts they saw.
    private func answerEverything(_ rig: Rig) async -> [String] {
        var seen: [String] = []
        var quiet = 0
        let deadline = ContinuousClock.now + .seconds(15)
        while ContinuousClock.now < deadline, quiet < 12 {
            if let alert = rig.alert, !alert.isBeingDismissed, !alert.isBeingPresented {
                quiet = 0
                let title = alert.title ?? ""
                if await tap(alert) {
                    seen.append(title)
                    _ = await eventually(seconds: 3) { rig.alert !== alert }
                }
            } else if let share = rig.share, !share.isBeingDismissed, !share.isBeingPresented {
                quiet = 0
                share.completionWithItemsHandler?(nil, false, nil, nil)
                share.dismiss(animated: true)
                _ = await eventually(seconds: 3) { rig.share !== share }
            } else {
                quiet = rig.clean ? quiet + 1 : 0
            }
            try? await Task.sleep(for: .milliseconds(100))
        }
        #expect(
            rig.clean,
            "left standing: alert \(rig.model.alert?.title ?? "-"), legacy \(rig.model.legacyInstallQuestion != nil), heat \(rig.model.askingToTurnOffHeatLimit), stop \(rig.model.confirmingStop), share \(rig.model.shareSheetUp), presented \(rig.presented.count)")
        return seen
    }

    /// Settings is shut, the guest has the keys, and Settings opens when asked:
    /// UIKit did not leave a sheet taken for presented.
    private func expectSettingsStillWorks(_ rig: Rig) async {
        #expect(!rig.model.sessionSettingsOpen && rig.model.guestHasKeys)
        rig.model.sessionSettingsOpen = true
        #expect(await eventually { rig.sheetIsUp }, "Settings does not open again")
    }

    private func raiseNotice(_ rig: Rig) {
        rig.model.alert = AppAlert(title: Self.notice, message: "Something happened.")
    }

    // MARK: Settings and the screens' alert

    @Test(arguments: [false, true])
    func anAlertInTheSameTurnAsSettingsIsShownAndSettingsOpensLater(settingsFirst: Bool) async throws {
        try await onScreen { rig in
            if settingsFirst { rig.model.sessionSettingsOpen = true }
            raiseNotice(rig)
            if !settingsFirst { rig.model.sessionSettingsOpen = true }
            #expect(await answerEverything(rig) == [Self.notice])
            await expectSettingsStillWorks(rig)
        }
    }

    @Test func settingsAskedWhileAnAlertComesUpOpensLater() async throws {
        try await onScreen { rig in
            raiseNotice(rig)
            try await Task.sleep(for: .milliseconds(50))
            rig.model.sessionSettingsOpen = true
            #expect(await answerEverything(rig) == [Self.notice])
            await expectSettingsStillWorks(rig)
        }
    }

    @Test(arguments: [0, 200])
    func anAlertRaisedWhileSettingsOpensIsShown(afterMilliseconds: Int) async throws {
        try await onScreen { rig in
            rig.model.sessionSettingsOpen = true
            #expect(await eventually { rig.root.presentedViewController?.isBeingPresented == true })
            try await Task.sleep(for: .milliseconds(afterMilliseconds))
            raiseNotice(rig)
            #expect(await answerEverything(rig) == [Self.notice])
            await expectSettingsStillWorks(rig)
        }
    }

    // MARK: Home's and the feedback sheets

    @Test(arguments: [false, true])
    func anAlertInTheSameTurnAsAHomeSheetIsShownAndTheSheetOpensLater(sheetFirst: Bool) async throws {
        try await onScreen(.home) { rig in
            if sheetFirst { rig.model.sheet = .info }
            raiseNotice(rig)
            if !sheetFirst { rig.model.sheet = .info }
            #expect(await answerEverything(rig) == [Self.notice])
            #expect(rig.model.sheet == nil)
            rig.model.sheet = .info
            #expect(await eventually { rig.sheetIsUp }, "the sheet does not open again")
        }
    }

    #if FEEDBACK_MAIL
    @Test(arguments: [false, true], [false, true])
    func anAlertInTheSameTurnAsSendFeedbackIsShownAndTheSheetOpensLater(fromBoot: Bool, sheetFirst: Bool) async throws {
        try await onScreen(fromBoot ? .booting(.normal) : .home) { rig in
            let flag: ReferenceWritableKeyPath<AppModel, Bool> = fromBoot ? \.feedbackFromBoot : \.feedbackSheetOpen
            if sheetFirst { rig.model[keyPath: flag] = true }
            raiseNotice(rig)
            if !sheetFirst { rig.model[keyPath: flag] = true }
            #expect(await answerEverything(rig) == [Self.notice])
            #expect(!rig.model[keyPath: flag])
            rig.model[keyPath: flag] = true
            #expect(await eventually { rig.sheetIsUp }, "the sheet does not open again")
        }
    }
    #endif

    // MARK: The questions

    @Test(arguments: [false, true])
    func theLegacyQuestionInTheSameTurnAsSettingsIsAskedAndSettingsOpensLater(settingsFirst: Bool) async throws {
        try await onScreen { rig in
            if settingsFirst { rig.model.sessionSettingsOpen = true }
            rig.model.legacyInstallQuestion = LegacyInstallQuestion(target: LegacyTarget(appLevel: 7, requiredLevel: 24))
            if !settingsFirst { rig.model.sessionSettingsOpen = true }
            #expect(await answerEverything(rig) == [LegacyInstallWords.title])
            await expectSettingsStillWorks(rig)
        }
    }

    private func showHeatNotice(_ rig: Rig) async throws {
        rig.model.previewThermalNotice()
        try await Task.sleep(for: .milliseconds(600))
    }

    @Test(arguments: [false, true])
    func theHeatQuestionInTheSameTurnAsSettingsIsAskedAndSettingsOpensLater(settingsFirst: Bool) async throws {
        try await onScreen { rig in
            try await showHeatNotice(rig)
            if settingsFirst { rig.model.sessionSettingsOpen = true }
            rig.model.askToTurnOffHeatLimit()
            if !settingsFirst { rig.model.sessionSettingsOpen = true }
            #expect(await answerEverything(rig) == [HeatLimitAlert.title])
            await expectSettingsStillWorks(rig)
        }
    }

    @Test func anAlertRaisedOverTheHeatQuestionIsShownAfterIt() async throws {
        try await onScreen { rig in
            try await showHeatNotice(rig)
            rig.model.askToTurnOffHeatLimit()
            #expect(await eventually { rig.alert?.title == HeatLimitAlert.title })
            raiseNotice(rig)
            try await Task.sleep(for: .seconds(1))
            #expect(rig.alert?.title == HeatLimitAlert.title, "the question was taken away")
            #expect(await answerEverything(rig) == [HeatLimitAlert.title, Self.notice])
        }
    }

    #if FEEDBACK_MAIL
    /// Stop and Send feedback sit side by side on the slow start's notice.
    @Test(arguments: [false, true])
    func theStopQuestionInTheSameTurnAsSendFeedbackIsAskedAndTheSheetOpensLater(sheetFirst: Bool) async throws {
        try await onScreen(.booting(.normal)) { rig in
            rig.model.clock = { 1_600 }
            rig.model.slowStart.begin(at: 1_000)
            _ = rig.model.updateSlowStart()
            try await Task.sleep(for: .milliseconds(700))
            if sheetFirst { rig.model.feedbackFromBoot = true }
            rig.model.askToStop()
            if !sheetFirst { rig.model.feedbackFromBoot = true }
            #expect(await answerEverything(rig) == [Self.stopTitle])
            #expect(!rig.model.feedbackFromBoot)
            rig.model.feedbackFromBoot = true
            #expect(await eventually { rig.sheetIsUp }, "the sheet does not open again")
        }
    }
    #endif

    // MARK: The bug report's share sheet

    private func report() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appending(path: "report-\(UUID().uuidString).zip")
        try Data("report".utf8).write(to: url)
        return url
    }

    @Test(arguments: [false, true])
    func theShareSheetInTheSameTurnAsSettingsLeavesSettingsWorking(settingsFirst: Bool) async throws {
        try await onScreen { rig in
            let file = try report()
            if settingsFirst { rig.model.sessionSettingsOpen = true }
            rig.model.share(file)
            if !settingsFirst { rig.model.sessionSettingsOpen = true }
            #expect(await eventually { rig.share != nil }, "no share sheet")
            #expect(await answerEverything(rig) == [])
            await expectSettingsStillWorks(rig)
        }
    }

    @Test(arguments: [false, true])
    func anAlertInTheSameTurnAsTheShareSheetIsShown(alertFirst: Bool) async throws {
        try await onScreen { rig in
            let file = try report()
            if alertFirst { raiseNotice(rig) }
            rig.model.share(file)
            if !alertFirst { raiseNotice(rig) }
            // The alert waits for the share sheet; it does not take it away.
            try await Task.sleep(for: .milliseconds(1500))
            #expect(rig.share != nil, "no share sheet")
            #expect(await answerEverything(rig) == [Self.notice])
            #expect(rig.model.guestHasKeys)
        }
    }
}
