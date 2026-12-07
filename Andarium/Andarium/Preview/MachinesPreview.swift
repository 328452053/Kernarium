// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import Foundation

/// Home's Virtual machines section in the Simulator preview: the virtual
/// machines are folders of a temporary root and the choice is a defaults
/// database of its own, both made again at each launch, so the screens show the
/// real switcher on made-up data and nothing of the person's.
@MainActor
enum MachinesPreview {
    static let suite = "andarium-machines-preview"

    /// nil where the launch states no virtual machines (no section is drawn).
    static func switcher(machines: String?, inUse: String?, next: String?) -> VirtualMachineSwitcher? {
        guard let machines else { return nil }
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("andarium-machines-\(UUID().uuidString)", isDirectory: true)
            .appendingPathComponent("Guests", isDirectory: true)
        let store = VirtualMachineStore(root: root)
        let made = machines.split(separator: ",").compactMap { try? store.create(name: String($0)) }
        let defaults = UserDefaults(suiteName: suite) ?? .standard
        defaults.removePersistentDomain(forName: suite)
        let choice = VirtualMachineChoice(defaults: defaults)
        func machine(named name: String?) -> VirtualMachine? { made.first { $0.name == name } }
        if let next, next != "Default" { choice.choose(machine(named: next)?.id) }
        return VirtualMachineSwitcher(store: store, choice: choice, inUse: machine(named: inUse), forget: { _ in true })
    }
}
