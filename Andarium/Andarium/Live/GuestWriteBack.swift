// SPDX-License-Identifier: GPL-2.0-or-later

import GuestHostCore

/// Asks the guest to write its storage back after the host has put something
/// there that the person expects to find again: an installed app, an imported
/// file. Android streams an APK into the page cache without forcing it to the
/// disk, and the page cache is memory of this process, so an app that iOS ends
/// without warning soon after the "installed" answer would lose the app. The
/// request is the runtime's sync (`GuestSettle.sync()`), which waits only for
/// a bounded time for the guest's reply.
///
/// A request that is refused, unconfirmed or too late is logged and goes no
/// further: the install or the copy it follows has succeeded, and the guest
/// writes its pages back by itself within the seconds the kernel arguments
/// allow (`guest_writeback.hpp`). A request is made on the thread of the
/// operation, after the guest's own answer and outside any retry, so the sync
/// of one action is not repeated by another.
nonisolated struct GuestWriteBack: Sendable {
    /// The runtime's sync; a test names a recording one.
    var settle: @Sendable () -> GuestSettle = { GuestSettle.sync() }
    /// Where the outcome is logged, with the application's prefix.
    var log: @Sendable (String) -> Void = { print("Andarium: " + $0) }

    init() {}

    init(settle: @escaping @Sendable () -> GuestSettle, log: @escaping @Sendable (String) -> Void) {
        self.settle = settle
        self.log = log
    }

    /// Requests the sync and logs what it reported, `reason` naming the action.
    /// It does not throw: its outcome never changes the action's.
    func request(reason: String) {
        log(settle().logLine(reason: reason))
    }
}
