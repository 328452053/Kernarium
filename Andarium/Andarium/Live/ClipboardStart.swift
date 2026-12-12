// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// What a start decides about the clipboard, once for the run. The run's
/// capability is the release's offer alone (the Paste card needs it whatever
/// the switch says); a run states it once, in the boot request's clipboard
/// bit, and nothing during the run changes it or what is decided here.
enum ClipboardStart {
    /// Whether the run writes Android's copies to this device: the guest's
    /// stored switch where automatic sync is offered, and `withoutSync` where
    /// it is not, when the switch is not read.
    static func receivesAndroidCopies(switchOn: Bool, syncOffered: Bool, withoutSync: Bool) -> Bool {
        syncOffered ? switchOn : withoutSync
    }
}
