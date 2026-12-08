// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import Foundation
import SwiftUI
import UIKit
@testable import Andarium

/// The snapshots of the profiles not in use, held in memory, with what was
/// deleted from which.
final class FakeProfileSnapshots: ProfileSnapshots, @unchecked Sendable {
    private let lock = NSLock()
    private var listings: [VirtualMachineID?: SnapshotFolderListing] = [:]
    private var removed: [Removal] = []
    private var refusal: SnapshotRefusal?

    struct Removal: Equatable {
        let snapshot: SnapshotID
        let machine: VirtualMachineID?
    }

    var removals: [Removal] { lock.withLock { removed } }

    func hold(_ items: [SnapshotSummary], of machine: VirtualMachineID?, unfinishedRestore: Bool = false) {
        lock.withLock {
            listings[machine] = SnapshotFolderListing(items: items, hasUnfinishedRestore: unfinishedRestore)
        }
    }

    func refuseDeletes(_ reason: SnapshotRefusal) {
        lock.withLock { refusal = reason }
    }

    func listing(of machine: VirtualMachineID?) async -> SnapshotFolderListing {
        lock.withLock { listings[machine] ?? SnapshotFolderListing() }
    }

    func delete(_ snapshot: SnapshotID, of machine: VirtualMachineID?) async throws {
        try lock.withLock {
            if let refusal { throw refusal }
            removed.append(Removal(snapshot: snapshot, machine: machine))
            listings[machine]?.items.removeAll { $0.id == snapshot }
        }
    }
}

/// A Home with several profiles: a folder of virtual machines and a defaults
/// database of its own, the snapshots of the one in use from a fake driver and
/// those of the others from `FakeProfileSnapshots`.
@MainActor
final class ProfilesTestHome {
    let root: URL
    private let suite = "andarium-profiles-test-\(UUID().uuidString)"
    let defaults: UserDefaults
    let others = FakeProfileSnapshots()
    let driver: FakeSnapshotDriver
    let model: AppModel
    private(set) var made: [String: VirtualMachine] = [:]

    /// `names` are made besides the ordinary one; `inUse` names the one this
    /// process runs, or nil for the ordinary one.
    init(_ names: [String] = [], inUse: String? = nil, snapshots: [SnapshotSummary] = []) throws {
        root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
            .appendingPathComponent("andarium-profiles-test-\(UUID().uuidString)", isDirectory: true)
        defaults = UserDefaults(suiteName: suite)!
        let host = HostDevice(
            name: "iPhone", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]), freeStorageBytes: 40_000_000_000)
        model = AppModel(
            guest: Guest.fresh(on: host), host: host,
            system: SystemInfo(
                version: "17", release: "20261109-los24-r20", kernel: "Linux 6.18", architecture: "arm64", appVersion: "1"),
            capabilities: .device, createRequirementBytes: 1 << 30)
        driver = FakeSnapshotDriver(items: snapshots)
        model.snapshotDriver = driver
        model.launchApplied = true
        model.driver = StubDriver(plan: .normal)
        model.phase = .home
        let store = VirtualMachineStore(root: root.appendingPathComponent("Guests"))
        for name in names {
            made[name] = try store.create(name: name)
        }
        // As a launch has it: the one in use is the one chosen.
        let choice = VirtualMachineChoice(defaults: defaults)
        choice.choose(inUse.flatMap { made[$0]?.id })
        model.machines = VirtualMachineSwitcher(
            store: store, choice: choice, inUse: inUse.flatMap { made[$0] }, forget: { _ in true })
        model.profiles.source = others
    }

    var machines: VirtualMachineSwitcher { model.machines! }

    func id(_ name: String) -> VirtualMachineID { made[name]!.id }

    /// Reads what the sheet reads when it opens.
    func read() async {
        await model.snapshots.reload()
        await model.profiles.load()
    }

    func remove() {
        try? FileManager.default.removeItem(at: root)
        defaults.removePersistentDomain(forName: suite)
    }
}

/// What a hosted screen says to accessibility.
@MainActor
enum ScreenTree {
    /// Every accessibility node under `node`, in tree order.
    static func nodes(in node: NSObject, depth: Int = 0) -> [NSObject] {
        guard depth < 64 else { return [] }
        var children = (node.accessibilityElements ?? []).compactMap { $0 as? NSObject }
        if let view = node as? UIView { children += view.subviews }
        return [node] + children.flatMap { nodes(in: $0, depth: depth + 1) }
    }

    static func labels(in node: NSObject) -> [String] { nodes(in: node).compactMap(\.accessibilityLabel) }

    static func element(labelled label: String, in node: NSObject) -> NSObject? {
        nodes(in: node).first { $0.accessibilityLabel == label }
    }

    /// Waits up to ten seconds for what `look` finds.
    static func eventually<Found>(_ look: () -> Found?) async -> Found? {
        let deadline = ContinuousClock.now + .seconds(10)
        while ContinuousClock.now < deadline {
            if let found = look() { return found }
            try? await Task.sleep(for: .milliseconds(50))
        }
        return look()
    }

    static func eventuallyTrue(_ condition: () -> Bool) async -> Bool {
        await eventually { condition() ? true : nil } == true
    }

    /// What is presented on top of everything over `controller`.
    static func top(over controller: UIViewController) -> UIViewController {
        var top = controller
        while let next = top.presentedViewController { top = next }
        return top
    }

    static func host(_ view: some View, model: AppModel, in lease: HostWindow.Lease) -> UIViewController {
        let controller = UIHostingController(rootView: view.environment(model))
        lease.window.rootViewController = controller
        return controller
    }
}
