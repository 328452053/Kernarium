// SPDX-License-Identifier: GPL-2.0-or-later

import GuestHostCore
import UIKit

extension StikDebugLink {
    /// The system's: `canOpenURL` needs `stikdebug` among the application's
    /// `LSApplicationQueriesSchemes` (its `Config/Info.plist`).
    static var live: StikDebugLink {
        StikDebugLink(
            canOpen: {
                canOpenFromInstalledApp(hosted: HostedRun.current) { UIApplication.shared.canOpenURL($0) }
            },
            open: { await UIApplication.shared.open($0, options: [:]) },
            bundleIdentifier: { Bundle.main.bundleIdentifier },
            processIdentifier: { getpid() })
    }
}
