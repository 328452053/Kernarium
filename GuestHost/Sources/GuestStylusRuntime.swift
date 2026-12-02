// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation
import GuestHostCore
import UIKit

extension GuestStylusState {
    /// The state of the guest's stylus, whose samples go to the loaded runtime
    /// (`kernarium_runtime_loader_send_stylus`). The runtime has the stylus
    /// only when the run asked for it (`kernarium_runtime_boot.stylus`).
    static func forRuntime() -> GuestStylusState {
        GuestStylusState { sample in
            var flags: UInt32 = 0
            if sample.inRange { flags |= UInt32(KERNARIUM_RUNTIME_STYLUS_IN_RANGE) }
            if sample.contact { flags |= UInt32(KERNARIUM_RUNTIME_STYLUS_CONTACT) }
            if sample.eraser { flags |= UInt32(KERNARIUM_RUNTIME_STYLUS_ERASER) }
            if sample.button { flags |= UInt32(KERNARIUM_RUNTIME_STYLUS_BUTTON) }
            if sample.noForce { flags |= UInt32(KERNARIUM_RUNTIME_STYLUS_NO_FORCE) }
            var report = kernarium_runtime_stylus_sample(
                struct_size: UInt32(MemoryLayout<kernarium_runtime_stylus_sample>.size), flags: flags,
                x: sample.x, y: sample.y, force: sample.force, altitude: sample.altitude,
                azimuth_x: sample.azimuthX, azimuth_y: sample.azimuthY, distance: sample.distance)
            kernarium_runtime_loader_send_stylus(&report)
        }
    }
}

extension GuestApplicationHost {
    /// What the system says of this process: whether it is the iPad app on a
    /// Vision Pro (from iOS 26.1; nil below it, which the hardware's name
    /// settles, `isiOSAppOnVision(answer:machine:)`).
    nonisolated static var systemVisionAnswer: Bool? {
        if #available(iOS 26.1, *) { return ProcessInfo.processInfo.isiOSAppOnVision }
        return nil
    }

    /// The hardware's own name: `uname`'s machine, which an iPad app on a
    /// Vision Pro reads as the Vision Pro's.
    nonisolated static func hardwareMachine() -> String {
        var name = utsname()
        guard uname(&name) == 0 else { return "" }
        return withUnsafeBytes(of: &name.machine) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
    }

    /// Whether this process's guest has a stylus device from boot: an iPad
    /// itself, never the iPad app on a Mac or on a Vision Pro. Both applications
    /// ask this and nothing else (the raw interface idiom is the iPad's on all
    /// three).
    @MainActor static var systemHasStylusDevice: Bool {
        hasStylusDevice(
            isPad: UIDevice.current.userInterfaceIdiom == .pad,
            isiOSAppOnMac: ProcessInfo.processInfo.isiOSAppOnMac,
            isiOSAppOnVision: isiOSAppOnVision(answer: systemVisionAnswer, machine: hardwareMachine()))
    }
}
