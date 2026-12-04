// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// What a start decides about the clipboard, once for the run.
enum ClipboardStart {
    /// The run's capability: the guest's stored switch and a release that
    /// offers the clipboard. A run states it once, in the boot request's
    /// clipboard bit, and nothing during the run changes it.
    static func capability(switchOn: Bool, releaseOffers: Bool) -> Bool {
        switchOn && releaseOffers
    }
}
