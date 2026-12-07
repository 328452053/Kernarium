// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import Foundation
import Testing
@testable import Andarium

/// Which virtual machine a launch runs and what belongs to it: a person's launch
/// follows the choice, a harness's or a test's never reads it and runs the
/// ordinary one, and what is derived from the virtual machine (the folder, the
/// adb key, the sender) is its own. The real resolution runs on a folder and a
/// defaults database of the test's own.
@Suite(.serialized)
@MainActor
final class VirtualMachineLaunchTests {
    private let root: URL
    private let suite = "andarium-launch-test-\(UUID().uuidString)"
    private let defaults: UserDefaults
    private let store: VirtualMachineStore

    init() throws {
        root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
            .appendingPathComponent("andarium-launch-test-\(UUID().uuidString)", isDirectory: true)
        defaults = try #require(UserDefaults(suiteName: suite))
        store = VirtualMachineStore(root: root.appendingPathComponent("Guests"))
    }

    deinit {
        try? FileManager.default.removeItem(at: root)
        defaults.removePersistentDomain(forName: suite)
    }

    private func entry(_ environment: [String: String] = [:], store override: VirtualMachineStore? = nil) -> AppEntry {
        AppEntry.fromArguments(environment: environment, defaults: defaults, store: override ?? store)
    }

    private var stored: String? { defaults.string(forKey: VirtualMachineChoice.key) }

    // MARK: A person's launch

    @Test func aPersonsLaunchRunsTheVirtualMachineTheyChoseWithItsOwnFolderAndKey() throws {
        let work = try store.create(name: "Work")
        VirtualMachineChoice(defaults: defaults).choose(work.id)
        let entry = entry()
        #expect(entry.target == .named(work))
        #expect(entry.machineStore != nil)
        #expect(entry.announcesWhatsNew)
        #expect(entry.guestFolder == work.directory)
        #expect(entry.adbKeyStore.tag == "\(AdbKeyStore.defaultTag).machine.\(work.id.rawValue)")
        #expect(entry.adbKeyStore.tag != AdbKeyStore.defaultTag)
        #expect(AppEntry.appsDirectory(in: work.directory).lastPathComponent == "AndroidApps")
    }

    @Test func anInstallThatNeverChoseRunsTheOrdinaryVirtualMachineAsMainDid() throws {
        _ = try store.create(name: "Work")
        let entry = entry()
        #expect(entry.target == .ordinary)
        #expect(entry.guestFolder == AppEntry.guestDirectory())
        #expect(entry.guestFolder.lastPathComponent == "Guest")
        #expect(entry.adbKeyStore.tag == AdbKeyStore.defaultTag)
        #expect(stored == nil)
        // The switcher is offered to a person's launch only.
        #expect(entry.machineStore != nil)
    }

    @Test func aChoiceThatCannotBeKeptStartsTheOrdinaryOneAndIsRemoved() throws {
        let work = try store.create(name: "Work")
        VirtualMachineChoice(defaults: defaults).choose(work.id)
        try FileManager.default.removeItem(at: work.directory)
        let entry = entry()
        #expect(entry.target == .ordinary)
        #expect(entry.guestFolder == AppEntry.guestDirectory())
        #expect(stored == nil)
    }

    // MARK: A harness's or a test's launch

    @Test func aHarnessLaunchWithoutAnInstanceRunsTheOrdinaryOneAndNeverReadsTheChoice() throws {
        let work = try store.create(name: "Work")
        VirtualMachineChoice(defaults: defaults).choose(work.id)
        let launches: [[String: String]] = [
            ["ANDARIUM_START": "normal"], ["ANDARIUM_START": "recovery"], ["KERNARIUM_ANDROID_BOOT_MODE": "recovery"],
            ["ANDARIUM_ERASE": "1"], ["ANDARIUM_ERASE": "1", "ANDARIUM_START": "normal"],
            ["KERNARIUM_VCPU_COUNT": "2"], ["ANDARIUM_STATS": "1"], ["ANDARIUM_THERMAL_STATE": "serious"],
            ["XCTestConfigurationFilePath": "/nowhere.xctestconfiguration"], ["ANDARIUM_INPUT_PROBE": "1"],
            // A setting that is malformed ends in no override, and is still a harness's.
            ["ANDARIUM_GUEST_INSTANCE": "not valid!"], ["ANDARIUM_START": "later"],
        ]
        for environment in launches {
            let entry = entry(environment)
            #expect(entry.target == .ordinary, "\(environment)")
            #expect(entry.machineStore == nil, "\(environment)")
            #expect(entry.guestFolder == AppEntry.guestDirectory(), "\(environment)")
            #expect(entry.adbKeyStore.tag == AdbKeyStore.defaultTag, "\(environment)")
            #expect(stored == work.id.rawValue, "the choice is untouched by \(environment)")
        }
    }

    @Test func anEraseAtLaunchActsOnTheOrdinaryVirtualMachineNotTheOneChosen() throws {
        let work = try store.create(name: "Work")
        VirtualMachineChoice(defaults: defaults).choose(work.id)
        try Data("data".utf8).write(to: work.directory.appendingPathComponent("data.img"))
        let launch = entry(["ANDARIUM_ERASE": "1", "ANDARIUM_START": "normal"])
        #expect(launch.overrides.erase && launch.overrides.start == .normal)
        // The folder the erase is taken to is the ordinary guest's, never the chosen one's.
        #expect(launch.guestFolder == AppEntry.guestDirectory())
        #expect(launch.guestFolder != work.directory)
        #expect(FileManager.default.fileExists(atPath: work.directory.appendingPathComponent("data.img").path))
    }

    @Test func anInstanceIsItsOwnGuestWhateverWasChosen() throws {
        let work = try store.create(name: "Work")
        VirtualMachineChoice(defaults: defaults).choose(work.id)
        for person in [[String: String](), ["ANDARIUM_START": "normal"]] {
            var environment = person
            environment["ANDARIUM_GUEST_INSTANCE"] = "run-1"
            let entry = entry(environment)
            #expect(entry.target == .isolated("run-1"))
            #expect(entry.machineStore == nil)
            #expect(entry.guestFolder == AppEntry.guestDirectory(instance: "run-1"))
            #expect(entry.adbKeyStore.tag == "\(AdbKeyStore.defaultTag).instance.run-1")
            #expect(stored == work.id.rawValue)
        }
    }

    @Test func aLaunchWithNoLibraryRunsTheOrdinaryOneAndOffersNoSwitcher() {
        let entry = AppEntry.fromArguments(environment: [:], defaults: defaults, store: nil)
        #expect(entry.target == .ordinary)
        #expect(entry.machineStore == nil)
    }

    @Test func aTestBuiltEntryHasNoSwitcherAndTheOrdinaryTarget() {
        let entry = AppEntry(overrides: LaunchOverrides())
        #expect(entry.target == .ordinary && entry.machineStore == nil)
        #expect(entry.guestFolder == AppEntry.guestDirectory())
        let model = AppModel(
            guest: nil, host: HostDevice(
                name: "iPhone", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]), freeStorageBytes: 1),
            system: SystemInfo(version: "17", release: "r2", kernel: "Linux", architecture: "arm64", appVersion: "1"),
            capabilities: .device, createRequirementBytes: 1)
        #expect(entry.makeSwitcher(for: model) == nil)
        #expect(model.machines == nil)
    }

    // MARK: The start's own housekeeping

    private func model() -> AppModel {
        AppModel(
            guest: nil, host: HostDevice(
                name: "iPhone", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]), freeStorageBytes: 1),
            system: SystemInfo(version: "17", release: "r2", kernel: "Linux", architecture: "arm64", appVersion: "1"),
            capabilities: .device, createRequirementBytes: 1)
    }

    @Test func aStartFinishesTheDeleteTheLastProcessLeftAndForgetsTheSender() throws {
        let work = try store.create(name: "Work")
        let leftover = try store.create(name: "Leftover")
        GuestSms.SenderMemory(defaults: defaults, owner: leftover.id).keep("Bank")
        GuestSms.SenderMemory(defaults: defaults, owner: work.id).keep("Mum")
        // A delete that ended before its last step: the folder was renamed, the record remains.
        try FileManager.default.moveItem(
            at: leftover.directory,
            to: store.root.appendingPathComponent(leftover.id.rawValue + VirtualMachineStore.pendingSuffix))
        // A folder a kill left between its creation and its record.
        let bare = store.root.appendingPathComponent(VirtualMachineID().rawValue)
        try FileManager.default.createDirectory(at: bare, withIntermediateDirectories: true)

        let entry = entry()
        let switcher = try #require(entry.makeSwitcher(for: model()))
        #expect(switcher.machines == [work])
        let names = try FileManager.default.contentsOfDirectory(atPath: store.root.path)
        #expect(names == [work.id.rawValue], "\(names)")
        #expect(GuestSms.SenderMemory(defaults: defaults, owner: leftover.id).sender == nil)
        #expect(GuestSms.SenderMemory(defaults: defaults, owner: work.id).sender == "Mum")
    }

    @Test func theSwitcherOfAPersonsLaunchKnowsTheOneInUseAndTheChoice() throws {
        let made = [try store.create(name: "Work"), try store.create(name: "Games")]
        let choice = VirtualMachineChoice(defaults: defaults)
        choice.choose(made[0].id)
        let entry = entry()
        let switcher = try #require(entry.makeSwitcher(for: model()))
        #expect(switcher.inUse == made[0] && switcher.chosenID == made[0].id && !switcher.isChangePending)
        // Another is chosen while this process runs: the entry is not run again, and the one in use stays.
        switcher.choose(made[1].id)
        #expect(switcher.inUse == made[0] && switcher.isChangePending)
        #expect(entry.target == .named(made[0]))
        #expect(stored == made[1].id.rawValue)
        // The next launch is the one chosen.
        #expect(self.entry().target == .named(made[1]))
    }

    // MARK: What each virtual machine keeps for itself

    @Test func eachVirtualMachineKeepsItsOwnSenderAndTheOrdinaryOneKeepsMainsValue() throws {
        let work = try store.create(name: "Work")
        VirtualMachineChoice(defaults: defaults).choose(work.id)
        defaults.set("Bank", forKey: "andarium.textMessageSender")
        let named = entry()
        let model = model()
        // The sender memory the model reads is the named one's, empty for it.
        model.smsSender = GuestSms.SenderMemory(defaults: defaults, owner: work.id)
        #expect(model.smsSender.sender == nil)
        model.smsSender.keep("Mum")
        #expect(defaults.string(forKey: "andarium.textMessageSender") == "Bank")
        #expect(defaults.string(forKey: "andarium.textMessageSender.\(work.id.rawValue)") == "Mum")
        // The erase of this virtual machine forgets this one's only.
        model.smsSender.forget()
        #expect(defaults.string(forKey: "andarium.textMessageSender") == "Bank")
        #expect(defaults.string(forKey: "andarium.textMessageSender.\(work.id.rawValue)") == nil)
        #expect(named.target == .named(work))
    }
}
