// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import GuestHostCore
import UIKit

extension StikDebugLink {
    /// The system's: `canOpenURL` needs `stikdebug` among the application's
    /// `LSApplicationQueriesSchemes` (Config/Info.plist), which is the
    /// installed application's own file, so a process that another
    /// application hosts skips the query (`making`).
    static var andariumLive: StikDebugLink {
        .making(
            executablePath: ProcessExecutable.path(), mainBundlePath: Bundle.main.bundlePath,
            mainBundleIdentifier: { Bundle.main.bundleIdentifier },
            canOpenURL: { UIApplication.shared.canOpenURL($0) },
            open: { await UIApplication.shared.open($0, options: [:]) },
            processIdentifier: { getpid() })
    }
}
