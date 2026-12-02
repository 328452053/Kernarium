// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import Foundation
import UIKit
import UniformTypeIdentifiers
import os

/// The device's pasteboard as the clipboard host uses it. `changeCount`,
/// `numberOfItems` and `hasStrings` are metadata: they never read content and
/// never prompt. `readText` is the one read of content, and the host calls it
/// only inside `paste(_:)`.
@MainActor
protocol ClipboardPasteboard: AnyObject {
    var changeCount: Int { get }
    var numberOfItems: Int { get }
    var hasStrings: Bool { get }
    func readText() -> ClipboardFrame.Body?
    func write(_ body: ClipboardFrame.Body, options: ClipboardWriteOptions)
    func clear()
}

/// `UIPasteboard.general`, or the pasteboard a test gives it.
@MainActor
final class SystemPasteboard: ClipboardPasteboard {
    private let pasteboard: UIPasteboard

    init(_ pasteboard: UIPasteboard = .general) { self.pasteboard = pasteboard }

    var changeCount: Int { pasteboard.changeCount }
    var numberOfItems: Int { pasteboard.numberOfItems }
    var hasStrings: Bool { pasteboard.hasStrings }

    /// Item zero only: the first item is the copy, and another item's text was never meant for Android.
    func readText() -> ClipboardFrame.Body? {
        let zero = IndexSet(integer: 0)
        guard let types = pasteboard.types(forItemSet: zero)?.first,
            let textType = types.first(where: { UTType($0)?.conforms(to: .plainText) == true }),
            let plain = pasteboard.values(forPasteboardType: textType, inItemSet: zero)?.first.flatMap(Self.text)
        else { return nil }
        let html = pasteboard.data(forPasteboardType: UTType.html.identifier, inItemSet: zero)?
            .first.flatMap { String(data: $0, encoding: .utf8) }
        // Markup of an item with no text is dropped: the host's rows for an empty copy take it from there.
        return ClipboardFrame.Body(plain: plain, html: plain.isEmpty ? nil : html)
    }

    private static func text(_ value: Any) -> String? {
        if let text = value as? String { return text }
        if let data = value as? Data { return String(data: data, encoding: .utf8) ?? String(data: data, encoding: .utf16) }
        return nil
    }

    /// One item, the plain text and the HTML if there is one, replacing what was there.
    func write(_ body: ClipboardFrame.Body, options: ClipboardWriteOptions) {
        var item: [String: Any] = [UTType.utf8PlainText.identifier: body.plain]
        if let html = body.html { item[UTType.html.identifier] = html }
        var keyed: [UIPasteboard.OptionsKey: Any] = [:]
        if options.localOnly { keyed[.localOnly] = true }
        if let milliseconds = options.expiresAfterMilliseconds {
            keyed[.expirationDate] = Date(timeIntervalSinceNow: Double(milliseconds) / 1000)
        }
        pasteboard.setItems([item], options: keyed)
    }

    func clear() { pasteboard.items = [] }
}

/// The connection to the guest's clipboard service, which `ClipboardStream` is.
protocol ClipboardLink: AnyObject {
    func open()
    func close()
    func send(_ frame: ClipboardFrame)
    /// The guest is paused or running again.
    func setPaused(_ paused: Bool)
}

extension ClipboardStream: ClipboardLink {}

/// vsock 5562, with the same bound on one attempt as the other private services'.
nonisolated struct ClipboardConnector: GuestStreamOpener {
    func openStream() throws -> Int32 {
        let descriptor = kernarium_runtime_loader_connect_vsock(ClipboardProtocol.port, 250)
        guard descriptor >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: -descriptor) ?? .EIO) }
        return descriptor
    }
}

/// The clipboard bridge's host half in a run: the machine (`ClipboardHost`), its
/// connection, the device's pasteboard, the key gate in front of Android's keys
/// and the clock. Every event of the system reaches the machine through here,
/// one at a time on the main thread, and the machine's deadlines run from one
/// timer that exists only while one is due.
///
/// The key outcomes (a paste that could not be made, a tap that was
/// confirmed) are slots: `pasteFailed` and `pasteConfirmed` do nothing until
/// something is attached to them.
@MainActor
final class ClipboardSync: GuestKeyGate, ClipboardPasting {
    private static let logger = Logger(subsystem: Bundle.main.bundleIdentifier ?? "Andarium", category: "clipboard")

    /// Called for a paste that could not be made (K8) and for a tap that was confirmed (C3).
    var pasteFailed: (@MainActor () -> Void)?
    var pasteConfirmed: (@MainActor () -> Void)?

    private(set) var host: ClipboardHost!
    private let bridge: Bridge
    private var timer: DispatchSourceTimer?
    private var timerDue: Int64?
    private var cancelLoad: (() -> Void)?
    private var stopped = false

    /// `deliver` hands a key to Android (it must not come back through the gate).
    /// `makeLink` builds the connection, which reports its events to the handler it is given.
    init(
        capability: Bool, pasteboard: (any ClipboardPasteboard)? = nil,
        deliver: @escaping (UInt32, Bool) -> Void,
        clock: @escaping () -> Int64 = { Int64(DispatchTime.now().uptimeNanoseconds / 1_000_000) },
        continuousClock: @escaping () -> Int64 = {
            Int64(clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) / 1_000_000)
        },
        makeLink: (@escaping @Sendable (ClipboardStream.Event) -> Void) -> any ClipboardLink = {
            ClipboardStream(opener: ClipboardConnector(), events: $0)
        }
    ) {
        bridge = Bridge(
            pasteboard: pasteboard ?? SystemPasteboard(), deliver: deliver, clock: clock, continuousClock: continuousClock)
        host = ClipboardHost(capability: capability, environment: bridge)
        bridge.sync = self
        bridge.link = makeLink { [weak self] event in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.linkEvent(event) } }
        }
    }

    // MARK: The run

    /// H0a.
    func guestWillStart() { run { host.guestWillStart() } }
    /// H1.
    func guestDidBoot() { run { host.guestDidBoot() } }
    /// H5: the run ends, or the guest restarts. Nothing arrives after it.
    func guestDidStop() { run { host.guestDidStop() } }
    func setGuestPaused(_ paused: Bool) {
        bridge.link?.setPaused(paused)
        run { host.setGuestPaused(paused) }
    }
    func willResignActive() { run { host.willResignActive() } }
    func didBecomeActive() { run { host.didBecomeActive() } }

    /// The run is over for good: the connection and the timer go.
    func stop() {
        stopped = true
        timer?.cancel()
        timer = nil
        bridge.link?.close()
    }

    /// One event of the connection.
    func linkEvent(_ event: ClipboardStream.Event) {
        guard !stopped else { return }
        switch event {
        case .opened: run { host.linkOpened() }
        case .attemptFailed: run { host.linkAttemptFailed() }
        case .lost: run { host.linkLost() }
        case .malformed: run { host.protocolError() }
        case .frame(let frame): run { host.received(frame) }
        }
    }

    // MARK: GuestKeyGate

    func gateKey(usage: UInt32, pressed: Bool) -> Bool {
        run { host.hardwareKey(usage: usage, pressed: pressed) }
    }

    func gateKeysReleased() { run { host.hardwareKeysReleased() } }
    var gateClaimsPaste: Bool { host.claimsPaste }
    func gatePaste() { run { host.paste() } }
    func gateResponderChanged(_ isFirstResponder: Bool) { run { host.responderChanged(isFirstResponder) } }

    // MARK: ClipboardPasting

    func pasteControlActivated() -> Int? { run { host.pasteControlActivated() } }
    func pasteControlLoading(cancel: @escaping () -> Void) { cancelLoad = cancel }
    func pasteControlLoaded(tapNo: Int, body: ClipboardFrame.Body?) { run { host.pasteControlLoaded(tapNo: tapNo, body: body) } }

    // MARK: Time

    /// Runs one event of the machine, then sets the timer for the next
    /// deadline: the machine decides what is due, and this only wakes it.
    @discardableResult
    private func run<T>(_ event: () -> T) -> T {
        defer { rearm() }
        return event()
    }

    private func rearm() {
        guard !stopped else { return }
        guard let wake = host.nextWake else {
            timer?.cancel()
            timer = nil
            timerDue = nil
            return
        }
        guard wake != timerDue else { return }
        timer?.cancel()
        timerDue = wake
        let delay = max(0, wake - bridge.now)
        let next = DispatchSource.makeTimerSource(queue: .main)
        next.schedule(deadline: .now() + .milliseconds(Int(min(delay, Int64(Int32.max)))))
        next.setEventHandler { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.timerDue = nil
                self.run { self.host.advance() }
            }
        }
        timer = next
        next.resume()
    }

    // MARK: What the machine uses

    /// The machine's environment: the clock, the connection, the pasteboard and Android's keys.
    @MainActor
    private final class Bridge: ClipboardHostEnvironment {
        weak var sync: ClipboardSync?
        var link: (any ClipboardLink)?
        private let pasteboard: any ClipboardPasteboard
        private let deliver: (UInt32, Bool) -> Void
        private let clock: () -> Int64
        private let continuousClock: () -> Int64

        init(
            pasteboard: any ClipboardPasteboard, deliver: @escaping (UInt32, Bool) -> Void, clock: @escaping () -> Int64,
            continuousClock: @escaping () -> Int64
        ) {
            self.pasteboard = pasteboard
            self.deliver = deliver
            self.clock = clock
            self.continuousClock = continuousClock
        }

        var now: Int64 { clock() }
        var continuousNow: Int64 { continuousClock() }
        func openLink() { link?.open() }
        func closeLink() { link?.close() }
        func send(_ frame: ClipboardFrame) { link?.send(frame) }
        var pasteboardCount: Int { pasteboard.changeCount }
        var pasteboardHasItems: Bool { pasteboard.numberOfItems > 0 }
        var pasteboardHasStrings: Bool { pasteboard.hasStrings }
        func readPasteboardText() -> ClipboardFrame.Body? { pasteboard.readText() }
        func writePasteboard(_ body: ClipboardFrame.Body, options: ClipboardWriteOptions) {
            pasteboard.write(body, options: options)
        }
        func clearPasteboard() { pasteboard.clear() }
        func deliverKey(usage: UInt32, pressed: Bool) { deliver(usage, pressed) }
        func pasteFailed() { sync?.pasteFailed?() }
        func pasteConfirmed() { sync?.pasteConfirmed?() }
        func cancelLoad() {
            sync?.cancelLoad?()
            sync?.cancelLoad = nil
        }
        /// Row ids, kinds and counts only: never the text.
        func trace(_ line: String) { ClipboardSync.logger.debug("\(line, privacy: .public)") }
    }
}
