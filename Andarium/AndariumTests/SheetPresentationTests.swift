// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import SwiftUI
import Testing
import UIKit
@testable import Andarium

/// Every sheet finds the model it reads, and Settings over a session keeps the
/// session's status bar hidden, at either height. On a Mac (Designed for iPad)
/// a sheet without either ends the application. While VoiceOver runs, that
/// Settings has the whole screen and nothing behind it takes a touch.
@MainActor
@Suite(.serialized)
struct SheetPresentationTests {
    private func eventually(_ condition: () -> Bool) async -> Bool {
        let deadline = ContinuousClock.now + .seconds(10)
        while !condition(), ContinuousClock.now < deadline {
            try? await Task.sleep(for: .milliseconds(50))
        }
        return condition()
    }

    private func model(phase: Phase = .home) -> AppModel {
        let host = HostDevice(
            name: "iPad", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]), freeStorageBytes: 40_000_000_000
        )
        let model = AppModel(
            guest: Guest.fresh(on: host), host: host,
            system: SystemInfo(version: "17", release: "r2", kernel: "Linux 6.18", architecture: "arm64, 4 KiB pages", appVersion: "1"),
            capabilities: .device, createRequirementBytes: 1
        )
        model.launchApplied = true
        model.driver = StubDriver(plan: .normal)
        model.phase = phase
        return model
    }

    /// Waits for the sheet `controller` presents to be on screen and to
    /// settle: its presentation preferences are read again after the
    /// transition.
    private func waitForSheet(of controller: UIViewController) async throws {
        let shown = await eventually {
            guard let presented = controller.presentedViewController else { return false }
            presented.view.layoutIfNeeded()
            return presented.view.window != nil
        }
        try #require(shown)
        try await Task.sleep(for: .seconds(1))
    }

    @Test(arguments: SheetKind.allCases)
    func homePresentsEverySheet(_ kind: SheetKind) async throws {
        let model = model()
        // The update detail shows nothing without the notice it reads.
        if kind == .appUpdate { model.appUpdate = AppUpdateFixture.notice(installed: ["altstore"]) }
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let controller = AndariumHostingController(
            rootView: RootView(entry: AppEntry(overrides: LaunchOverrides())).environment(model), model: model)
        lease.window.rootViewController = controller
        try #require(await eventually { controller.viewIfLoaded?.window != nil })
        model.sheet = kind
        try await waitForSheet(of: controller)
        model.sheet = nil
        #expect(await eventually { controller.presentedViewController == nil })
    }

    private struct SessionStandIn: View {
        let model: AppModel
        let large: Bool
        @State private var settings = false

        var body: some View {
            Color.black
                .statusBarHidden(true)
                .sessionSettings(isPresented: $settings, large: large, model: model)
                .task { settings = true }
        }
    }

    @Test(arguments: [false, true])
    func sessionSettingsKeepTheStatusBarHidden(large: Bool) async throws {
        let model = model(phase: .running(.normal))
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let controller = AndariumHostingController(rootView: SessionStandIn(model: model, large: large), model: model)
        lease.window.rootViewController = controller
        try await waitForSheet(of: controller)
        #expect(lease.scene.statusBarManager?.isStatusBarHidden == true)
        controller.dismiss(animated: false)
        #expect(await eventually { controller.presentedViewController == nil })
    }

    // MARK: Settings and VoiceOver

    /// VoiceOver as the model reads it, switched as the system switches it:
    /// with its notification.
    @MainActor
    private final class VoiceOver {
        var running: Bool
        /// A change nothing tells the sheet of: VoiceOver is on from the second read, with no notification.
        var turnsOnAfterTheFirstRead = false

        init(_ running: Bool) { self.running = running }

        func read() -> Bool {
            defer {
                if turnsOnAfterTheFirstRead {
                    turnsOnAfterTheFirstRead = false
                    running = true
                }
            }
            return running
        }

        func turn(_ on: Bool) {
            running = on
            NotificationCenter.default.post(name: UIAccessibility.voiceOverStatusDidChangeNotification, object: nil)
        }
    }

    /// The sheet over a window as UIKit has it.
    private struct Settings {
        let detents: Set<UISheetPresentationController.Detent.Identifier>
        let selected: UISheetPresentationController.Detent.Identifier?
        /// A touch outside the sheet reaches what is behind it.
        let behindTakesTouches: Bool
        /// Where the sheet is in the window.
        let frame: CGRect
        /// The sheet reaches the top of the window and most of the way down.
        let tall: Bool
        let wholeWidth: Bool

        /// One height, the whole screen, and nothing behind it in reach.
        var hasTheWholeScreen: Bool { detents == [.large] && !behindTakesTouches && tall && wholeWidth }
        /// Both heights, at the lower one, over a screen that takes touches.
        var isAtHalfHeight: Bool {
            detents == [.medium, .large] && selected != .large && behindTakesTouches && !tall
        }
    }

    private func settings(over controller: UIViewController, in window: UIWindow) -> Settings? {
        guard let presented = controller.presentedViewController,
              let sheet = presented.sheetPresentationController else { return nil }
        let frame = presented.view.convert(presented.view.bounds, to: window)
        // Places the sheet does not cover: at its full height the top of the window can be on it.
        let bounds = window.bounds
        let outside = [
            CGPoint(x: bounds.midX, y: window.safeAreaInsets.top + 2), CGPoint(x: bounds.midX, y: 2),
            CGPoint(x: 2, y: bounds.midY), CGPoint(x: bounds.maxX - 2, y: bounds.midY), CGPoint(x: 2, y: 2),
        ].filter { !frame.contains($0) }
        return Settings(
            detents: Set(sheet.detents.map(\.identifier)), selected: sheet.selectedDetentIdentifier,
            behindTakesTouches: outside.contains {
                window.hitTest($0, with: nil)?.isDescendant(of: controller.view) == true
            },
            frame: frame,
            tall: frame.minY < 100 && frame.maxY > window.bounds.maxY - 100,
            wholeWidth: frame.width > window.bounds.width - 40)
    }

    /// Presents Settings over a session and hands `body` a wait for a state
    /// of it.
    private func overASession(
        voiceOver: VoiceOver, large: Bool = false, fold: FoldReading? = nil,
        _ body: (_ becomes: (@MainActor (Settings) -> Bool) async -> Bool) async throws -> Void
    ) async throws {
        let model = model(phase: .running(.normal))
        model.fold = fold
        model.voiceOverRunning = { voiceOver.read() }
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let controller = AndariumHostingController(rootView: SessionStandIn(model: model, large: large), model: model)
        // The controller reads the display it is on, over the model's fold.
        if let fold { controller.foldReader.stub = { fold } }
        lease.window.rootViewController = controller
        try await waitForSheet(of: controller)
        try await body { condition in
            await eventually { settings(over: controller, in: lease.window).map(condition) == true }
        }
        controller.dismiss(animated: false)
        #expect(await eventually { controller.presentedViewController == nil })
    }

    @Test(arguments: [false, true])
    func underVoiceOverSessionSettingsHasTheWholeScreen(large: Bool) async throws {
        try await overASession(voiceOver: VoiceOver(true), large: large) { becomes in
            #expect(await becomes { $0.hasTheWholeScreen })
        }
    }

    @Test func voiceOverTurningOnTakesSessionSettingsFromHalfHeightToTheWholeScreen() async throws {
        // Where an ordinary sheet is at its full height. The system decides: on an iPad, iOS 26 gives a card in
        // the middle of the screen and iOS 27 one that reaches from near the top to the bottom.
        var full = CGRect.null
        try await overASession(voiceOver: VoiceOver(false), large: true) { becomes in
            #expect(await becomes {
                full = $0.frame
                return $0.selected == .large
            })
        }
        let voiceOver = VoiceOver(false)
        try await overASession(voiceOver: voiceOver) { becomes in
            var half = CGRect.null
            #expect(await becomes {
                half = $0.frame
                return $0.isAtHalfHeight
            })
            #expect(full.height > half.height + 100, "the full height \(full) over the half height \(half)")
            voiceOver.turn(true)
            #expect(await becomes { $0.hasTheWholeScreen })
            // Off again: the half height is offered, and the sheet stays at the full height.
            voiceOver.turn(false)
            var after = CGRect.null
            let stayed = await becomes {
                after = $0.frame
                return $0.detents == [.medium, .large] && $0.selected == .large
                    && abs(after.minY - full.minY) < 1 && abs(after.height - full.height) < 1
                    && abs(after.minX - full.minX) < 1 && abs(after.width - full.width) < 1
            }
            #expect(stayed, "after VoiceOver the sheet is at \(after), an ordinary full height at \(full)")
        }
    }

    /// VoiceOver turns on after the sheet read it and before it listened for the change, which no notification
    /// reaches: it is read again as the sheet appears.
    @Test func voiceOverTurningOnBeforeTheSheetListensIsReadWhenItAppears() async throws {
        let voiceOver = VoiceOver(false)
        voiceOver.turnsOnAfterTheFirstRead = true
        try await overASession(voiceOver: voiceOver) { becomes in
            #expect(await becomes { $0.hasTheWholeScreen })
        }
    }

    @Test(arguments: FoldSessionHostingTests.Pose.keepingSheetHeights([.turnedBook]))
    func underVoiceOverSessionSettingsLeavesTheFold(_ pose: FoldSessionHostingTests.Pose) async throws {
        let voiceOver = VoiceOver(false)
        try await overASession(voiceOver: voiceOver, fold: pose.reading) { becomes in
            let atTheFold: (Settings) -> Bool = {
                $0.detents.count == 1 && $0.detents != [.large] && $0.behindTakesTouches && !$0.tall && $0.wholeWidth
            }
            #expect(await becomes(atTheFold))
            voiceOver.turn(true)
            #expect(await becomes { $0.hasTheWholeScreen })
            voiceOver.turn(false)
            #expect(await becomes(atTheFold))
        }
    }
}
