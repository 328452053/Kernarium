// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import Foundation
import SwiftUI
import Testing
import UIKit
@testable import Andarium

/// The card over the session that offers a copy made on this device (`ClipboardOffer.swift`): it shows, is told to
/// VoiceOver once, goes by itself after `ClipboardOffer.lingerFor` (never while VoiceOver runs), is replaced by the
/// next copy's card, and goes with a close, a tap or the run.
@MainActor
struct ClipboardOfferTests {
    private func setup(voiceOver: Bool = false) -> (model: AppModel, pace: ClipboardNoticePace) {
        let host = HostDevice(
            name: "iPhone", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]),
            freeStorageBytes: 40_000_000_000)
        let system = SystemInfo(
            version: "17", release: "r2", kernel: "Linux 6.18", architecture: "arm64, 4 KiB pages", appVersion: "1")
        let model = AppModel(
            guest: Guest.fresh(on: host), host: host, system: system, capabilities: .device, createRequirementBytes: 1)
        let pace = ClipboardNoticePace()
        pace.attach(to: model)
        model.voiceOverRunning = { voiceOver }
        return (model, pace)
    }

    /// The Paste control neither moves nor is made again while the offer is up, whatever notices arrive: a tap on a
    /// control that moves is one iOS asks permission for.
    @Test(.timeLimit(.minutes(1))) func noticesThatArriveLaterLeaveThePasteControlWhereItIs() async throws {
        let (model, _) = setup()
        model.phase = .running(.normal)
        model.clipboardPaste = StillPaste()
        let lease = try await HostWindow.take()
        defer { lease.give() }
        // Over the top, as the session stacks it.
        let controller = UIHostingController(
            rootView: Color.clear.overlay(alignment: .top) { SessionNoticesOverlay() }
                .environment(model).dynamicTypeSize(.large).frame(width: 390))
        lease.window.rootViewController = controller
        model.offerClipboardPaste()
        func control() -> ClipboardPasteTarget? {
            controller.view.layoutIfNeeded()
            var views: [UIView] = [controller.view]
            while let view = views.popLast() {
                if let target = view as? ClipboardPasteTarget { return target }
                views += view.subviews
            }
            return nil
        }
        for _ in 0..<200 where control()?.measured.width ?? 0 == 0 { try await Task.sleep(for: .milliseconds(10)) }
        // The system's size arrives after the control is in the window; the place is the one after it.
        try await Task.sleep(for: .seconds(1))
        let first = try #require(control(), "the card has no Paste control")
        let place = first.convert(first.bounds, to: nil)
        #expect(place.height > 0 && place.width > 0)
        model.previewGraphicsNotice()
        model.previewNetworkNotice(.wifi)
        model.previewThermalNotice()
        try await Task.sleep(for: .seconds(1))
        let later = try #require(control())
        #expect(later === first, "the control was made again")
        #expect(later.convert(later.bounds, to: nil) == place)
    }

    @Test func theCardShowsIsToldOnceAndStaysForEightSeconds() async {
        let (model, pace) = setup()
        #expect(model.clipboardOffer == nil)
        model.offerClipboardPaste()
        #expect(model.clipboardOffer != nil)
        #expect(pace.told == [ClipboardWords.offerAnnouncement])
        #expect(await ClipboardNoticePace.until { pace.waits.count == 1 })
        #expect(pace.waits == [.seconds(8)], "the stay is the one constant")
    }

    @Test func theCardGoesByItselfWhenItsTimeEnds() async {
        let (model, pace) = setup()
        model.offerClipboardPaste()
        #expect(await ClipboardNoticePace.until { pace.waits.count == 1 })
        pace.release(0)
        #expect(await ClipboardNoticePace.until { model.clipboardOffer == nil })
    }

    @Test func aNewCopyBringsACardOfItsOwnAndTheEarlierTimeDoesNotTakeItAway() async {
        let (model, pace) = setup()
        model.offerClipboardPaste()
        let first = model.clipboardOffer
        #expect(await ClipboardNoticePace.until { pace.waits.count == 1 })
        model.offerClipboardPaste()
        let second = model.clipboardOffer
        #expect(second != nil)
        #expect(second != first, "a fresh card, and so a fresh control: iOS refuses one made before")
        #expect(await ClipboardNoticePace.until { pace.waits.count == 2 })
        pace.release(0)
        try? await Task.sleep(for: .milliseconds(30))
        #expect(model.clipboardOffer == second, "the first card's time ended: the second has its own whole time")
        pace.release(1)
        #expect(await ClipboardNoticePace.until { model.clipboardOffer == nil })
    }

    @Test func underVoiceOverTheCardHasNoTimeAndStaysUntilItIsDismissed() async {
        let (model, pace) = setup(voiceOver: true)
        model.offerClipboardPaste()
        try? await Task.sleep(for: .milliseconds(30))
        #expect(pace.waits.isEmpty, "no time is kept while VoiceOver runs")
        #expect(model.clipboardOffer != nil)
        #expect(pace.told == [ClipboardWords.offerAnnouncement])
        model.endClipboardOffer()
        #expect(model.clipboardOffer == nil)
    }

    @Test func theCloseButtonAndTheEndOfTheRunTakeTheCardAway() async {
        let (model, pace) = setup()
        model.offerClipboardPaste()
        model.endClipboardOffer()
        #expect(model.clipboardOffer == nil)
        model.offerClipboardPaste()
        #expect(await ClipboardNoticePace.until { pace.waits.count == 2 })
        model.endClipboardNotice()
        #expect(model.clipboardOffer == nil, "the run's end takes the card with the notice")
        model.offerClipboardPaste()
        model.runEnded(RunEnd(result: 0), uptimeSeconds: nil)
        #expect(model.clipboardOffer == nil, "the model's run end clears it too")
    }

    /// The card's stay is one constant, as the owner's choice of it is pending: eight seconds.
    @Test func theStayIsEightSeconds() {
        #expect(ClipboardOffer.lingerFor == .seconds(8))
    }
}

/// The control of a card that is only measured: nothing taps it.
@MainActor
private final class StillPaste: ClipboardPasting {
    func pasteControlActivated() -> Int? { nil }
    func pasteControlLoading(cancel: @escaping () -> Void) {}
    func pasteControlLoaded(tapNo: Int, body: ClipboardFrame.Body?) {}
}
