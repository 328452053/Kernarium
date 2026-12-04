// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import GuestHostCore
import MachO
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

extension HostedRun {
    /// Whether this process runs inside another application, which the start
    /// record says (`StartRecord.hosted`).
    nonisolated static let current = isHosted(
        executablePath: ProcessExecutable.path(), mainBundlePath: Bundle.main.bundlePath)
}

/// Where the system says this process's executable is.
nonisolated enum ProcessExecutable {
    /// The path the kernel recorded when it started the process, which no
    /// library of the process can change, and failing that the one dyld
    /// reports; nil when neither is read.
    static func path() -> String? {
        kernelPath() ?? dyldPath()
    }

    private static func kernelPath() -> String? {
        var request: [Int32] = [CTL_KERN, KERN_PROCARGS2, getpid()]
        var size = 0
        guard sysctl(&request, UInt32(request.count), nil, &size, nil, 0) == 0, size > 0, size <= 4 << 20 else {
            return nil
        }
        var bytes = [UInt8](repeating: 0, count: size)
        guard sysctl(&request, UInt32(request.count), &bytes, &size, nil, 0) == 0 else { return nil }
        return HostedRun.executablePath(fromProcessArguments: Array(bytes.prefix(size)))
    }

    private static func dyldPath() -> String? {
        var size: UInt32 = 0
        _ = _NSGetExecutablePath(nil, &size)
        guard size > 0 else { return nil }
        var buffer = [CChar](repeating: 0, count: Int(size))
        guard _NSGetExecutablePath(&buffer, &size) == 0 else { return nil }
        return String(validatingCString: buffer)
    }
}
