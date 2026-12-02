// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import Foundation

/// How Andarium reaches StikDebug for Home's "Turn on JIT": whether it can be
/// opened, opening it with the call (`StikDebugRequest`), and the two facts the
/// call names about this process. The application gives the system's
/// (`Live/StikDebugLive.swift`); a test gives its own, so that nothing opens
/// another application.
struct StikDebugLink {
    /// StikDebug is installed and can be opened (`canOpenURL`), or may be: in
    /// a process that another application hosts (`HostedRun`) the system
    /// answers for the host's own Info.plist, which no query can pass, so the
    /// call is offered and the system says whether it was opened.
    var canOpen: @MainActor () -> Bool
    /// Opens the call; false when the system did not open it.
    var open: @MainActor (URL) async -> Bool
    /// The bundle identifier of the application this process is, read when
    /// the call is made: a sideloading tool signs a copy under another one,
    /// and in a hosted process it is the host's, the application that is
    /// actually running and that StikDebug returns to.
    var bundleIdentifier: @MainActor () -> String?
    var processIdentifier: @MainActor () -> Int32
}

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
