// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import Foundation

import GuestHostCore

extension StikDebugLink {
    /// The link for a process whose executable is at `executablePath`, with
    /// the system's `canOpenURL` and `open` and the bundle identifier the
    /// application reports. In an ordinary install (the executable is inside
    /// `mainBundlePath`) it is the system's, call for call. In a hosted one
    /// the host's identifier, read from the bundle that holds the executable,
    /// replaces the reported one, which stays the answer when the host's
    /// cannot be read (the attach does not depend on it, only where StikDebug
    /// returns to afterwards).
    static func making(
        executablePath: String?, mainBundlePath: String?,
        mainBundleIdentifier: @escaping @MainActor () -> String?,
        canOpenURL: @escaping @MainActor (URL) -> Bool,
        open: @escaping @MainActor (URL) async -> Bool,
        processIdentifier: @escaping @MainActor () -> Int32
    ) -> StikDebugLink {
        let hosted = HostedRun.isHosted(executablePath: executablePath, mainBundlePath: mainBundlePath)
        return StikDebugLink(
            canOpen: { hosted || canOpenURL(StikDebugRequest.probe) },
            open: open,
            bundleIdentifier: {
                if hosted, let executablePath, let host = HostedRun.hostIdentifier(executablePath: executablePath) {
                    return host
                }
                return mainBundleIdentifier()
            },
            processIdentifier: processIdentifier)
    }
}
