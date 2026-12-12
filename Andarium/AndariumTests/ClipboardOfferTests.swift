// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import Foundation
import Testing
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
