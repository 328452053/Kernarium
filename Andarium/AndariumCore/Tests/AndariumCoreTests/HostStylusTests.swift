// SPDX-License-Identifier: GPL-2.0-or-later

import Testing

@testable import AndariumCore

/// Which devices give the guest a stylus from boot.
struct HostStylusTests {
    private func device(_ idiom: HostDevice.Idiom) -> HostDevice {
        HostDevice(
            name: "device", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]),
            freeStorageBytes: 40_000_000_000, idiom: idiom, hasHaptics: false, hasCompass: false,
            hasCamera: false, memoryEntitlements: .notApplicable)
    }

    @Test func onlyAnIPadHasOne() {
        #expect(device(.pad).hasStylusDevice)
        #expect(!device(.phone).hasStylusDevice)
        #expect(!device(.mac).hasStylusDevice)
    }
}
