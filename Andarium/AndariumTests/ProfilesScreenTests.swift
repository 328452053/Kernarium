// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import Foundation
import SwiftUI
import Testing
import UIKit
@testable import Andarium

/// The Profiles sheet: one tree per profile, the one in use first; what each
/// root says and VoiceOver reads; the folding of long trees; the unreadable
/// list and a profile being deleted; and the screen itself.
/// SwiftUI publishes its accessibility elements only while application
/// accessibility is on (the Simulator preference
/// `ApplicationAccessibilityEnabled`); a run without it finds none and fails.
@Suite(.serialized)
@MainActor
final class ProfilesScreenTests {
    // The model of a test adopts the process's App Intent hub, which the suites
    // of Add to Home Screen replace: these take turns with them (`AndroidAppsHubLock`).
    init() async { await AndroidAppsHubLock.shared.acquire() }
    deinit { Task { await AndroidAppsHubLock.shared.release() } }

    private func items(_ count: Int, prefix: String = "s") -> [SnapshotSummary] {
        (0..<count).map { SnapshotSample.item("\(prefix)\($0)", ago: Double($0 + 1)) }
    }

    // MARK: The trees

    @Test func theProfileInUseComesFirstThenTheOthersAsTheChoicesAreListed() async throws {
        let home = try ProfilesTestHome(["Games", "Work"], inUse: "Work")
        defer { home.remove() }
        await home.read()
        let defaultName = VirtualMachineWords.defaultName
        #expect(home.model.profiles.trees.map(\.name) == ["Work", defaultName, "Games"])
        #expect(home.model.profiles.trees.map(\.standing) == [.inUse, .other, .other])
        home.machines.choose(home.id("Games"))
        #expect(home.model.profiles.trees.map(\.standing) == [.inUse, .other, .chosen])
        // Choosing the one in use again takes the choice back.
        home.machines.choose(home.id("Work"))
        #expect(home.model.profiles.trees.map(\.standing) == [.inUse, .other, .other])
    }

    @Test func aRootSaysWhereItsProfileStandsAndHowManySnapshotsItHas() async throws {
        let home = try ProfilesTestHome(["Games", "Travel", "Work"], inUse: "Work", snapshots: items(2))
        defer { home.remove() }
        let trees = { home.model.profiles.trees }
        // Before anything is read, only where each stands is said.
        #expect(trees().map { $0.line(total: nil) } == [VirtualMachineWords.inUse, "", "", ""])
        home.others.hold(items(3), of: home.id("Games"))
        home.others.hold(items(1), of: home.id("Travel"))
        home.machines.choose(home.id("Travel"))
        await home.read()
        let total = try #require(home.model.snapshots.total)
        let inUse = "In use \u{00B7} \(SnapshotWords.homeSubtitle(count: 2, total: total))"
        #expect(trees().map { $0.line(total: total) } == [
            inUse, "No snapshots", "3 snapshots", "Chosen for next start \u{00B7} 1 snapshot",
        ])
        #expect(trees()[0].spoken(total: total, locale: Locale(identifier: "en_US"))
            == "Work, In use, \(SnapshotWords.homeSubtitle(count: 2, total: total))")
        #expect(trees()[0].spoken(total: total, locale: Locale(identifier: "ja_JP"))
            == "Work\u{3001}In use\u{3001}\(SnapshotWords.homeSubtitle(count: 2, total: total))")
    }

    @Test func aTreeInUseFoldsPastEightToSixAndAnyOtherPastThreeToOne() {
        let shown = { ProfileTree.shown(of: $0, inUse: $1, unfolded: $2) }
        #expect([0, 1, 8, 9, 24].map { shown($0, true, false) } == [0, 1, 8, 6, 6])
        #expect([0, 1, 3, 4, 24].map { shown($0, false, false) } == [0, 1, 3, 1, 1])
        #expect([9, 24].map { shown($0, true, true) } == [9, 24])
        #expect([4, 24].map { shown($0, false, true) } == [4, 24])
    }

    @Test func unfoldingLastsUntilTheSheetCloses() async throws {
        let home = try ProfilesTestHome(["Games"])
        defer { home.remove() }
        let games = ProfileKey(id: home.id("Games"))
        home.model.profiles.unfold(games)
        #expect(home.model.profiles.unfolded == [games])
        home.model.profiles.closed()
        #expect(home.model.profiles.unfolded.isEmpty)
    }

    @Test func aListThatCannotBeReadShowsOnlyTheProfileInUse() async throws {
        let home = try ProfilesTestHome(["Games", "Work"], inUse: "Work")
        defer { home.remove() }
        // A file where the folder of virtual machines is: nothing can be listed.
        let guests = home.root.appendingPathComponent("Guests")
        try FileManager.default.removeItem(at: guests)
        try Data().write(to: guests)
        home.machines.refresh()
        #expect(!home.machines.isReadable)
        await home.read()
        #expect(home.model.profiles.trees.map(\.name) == ["Work"])
        #expect(home.model.profiles.trees.map(\.standing) == [.inUse])
    }

    @Test func aProfileBeingDeletedLosesItsTreeAndIsNamedAfterTheOthers() async throws {
        let home = try ProfilesTestHome(["Games", "Travel"])
        defer { home.remove() }
        await home.read()
        let travel = try #require(home.made["Travel"])
        home.machines.requestDelete(travel)
        home.machines.confirmDelete()
        #expect(home.machines.deleting == travel)
        #expect(!home.model.profiles.trees.map(\.name).contains("Travel"))
        #expect(await ScreenTree.eventuallyTrue { !home.machines.isDeleting })
        #expect(home.machines.deleting == nil)
        #expect(home.model.profiles.trees.map(\.name) == [VirtualMachineWords.defaultName, "Games"])
    }

    @Test func aSnapshotOperationThatFailsIsToldInTheSheet() async throws {
        let home = try ProfilesTestHome(snapshots: items(1))
        defer { home.remove() }
        home.model.sheet = .profiles
        await home.read()
        home.driver.nextRefusal = .busy
        await home.model.snapshots.delete(home.model.snapshots.items[0].id)
        #expect(home.model.snapshots.problem != nil)
        #expect(home.model.alert == nil)
    }

    // MARK: Home's row

    @Test func homesRowNamesTheProfileInUseItsSnapshotsAndTheNextStart() {
        let row = { (snapshots: String?, next: String?, readable: Bool) in
            ProfilesSummary(inUse: "Work", snapshots: snapshots, next: next, isReadable: readable)
        }
        let english = Locale(identifier: "en_US")
        // Not yet read: the line holds its height and says nothing.
        #expect(row(nil, nil, true).line == "\u{00A0}")
        #expect(row(nil, nil, true).note == nil)
        #expect(row(nil, nil, true).spoken(locale: english) == "Profiles")
        #expect(row(nil, "Games", true).spoken(locale: english) == "Profiles, Next start: Games")
        #expect(row("No snapshots", nil, true).line == "Work \u{00B7} No snapshots")
        let pending = row("5 snapshots", "Games", true)
        #expect(pending.note?.text == "Next start: Games" && pending.note?.accented == true)
        #expect(pending.spoken(locale: english) == "Profiles, Work \u{00B7} 5 snapshots, Next start: Games")
        #expect(pending.spoken(locale: Locale(identifier: "zh_CN"))
            == "Profiles\u{3001}Work \u{00B7} 5 snapshots\u{3001}Next start: Games")
        // A list that cannot be read says so in the choice's place.
        let unreadable = row("No snapshots", "Games", false)
        #expect(unreadable.note?.text == VirtualMachineWords.unreadable && unreadable.note?.accented == false)
    }

    @Test func homeHasOneProfilesRowInPlaceOfSnapshotsWhereThereAreProfiles() async throws {
        let home = try ProfilesTestHome(["Games", "Work"], inUse: "Work", snapshots: items(2))
        defer { home.remove() }
        home.machines.choose(home.id("Games"))
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let screen = ScreenTree.host(ScrollView { SystemSection() }, model: home.model, in: lease)
        let manage = { ScreenTree.element(labelled: ProfileWords.manage, in: screen.view) }
        let said = {
            ScreenTree.labels(in: screen.view).first {
                $0.hasPrefix("Profiles, Work \u{00B7} 2 snapshots") && $0.hasSuffix(", Next start: Games")
            }
        }
        #expect(await ScreenTree.eventuallyTrue { manage() != nil && said() != nil },
            "labels \(ScreenTree.labels(in: screen.view))")
        #expect(ScreenTree.element(labelled: SnapshotWords.manageAccessibility, in: screen.view) == nil)
        #expect(ScreenTree.labels(in: screen.view).contains(ProfileWords.eachHasItsOwn))
        #expect(manage()?.accessibilityActivate() == true)
        #expect(home.model.sheet == .profiles)
    }

    @Test func homeWithoutProfilesKeepsTheSnapshotsRow() async throws {
        let home = try ProfilesTestHome(snapshots: items(2))
        defer { home.remove() }
        home.model.machines = nil
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let screen = ScreenTree.host(ScrollView { SystemSection() }, model: home.model, in: lease)
        #expect(await ScreenTree.eventuallyTrue {
            ScreenTree.element(labelled: SnapshotWords.manageAccessibility, in: screen.view) != nil
        }, "labels \(ScreenTree.labels(in: screen.view))")
        #expect(ScreenTree.element(labelled: ProfileWords.manage, in: screen.view) == nil)
        #expect(!ScreenTree.labels(in: screen.view).contains(ProfileWords.eachHasItsOwn))
    }

    @Test func theRootCardsTakeOpensTheProfilesSheetAndAsksForAName() async throws {
        let home = try ProfilesTestHome(snapshots: items(1))
        defer { home.remove() }
        home.model.takeSnapshotBeforeRootedUpdate()
        #expect(home.model.sheet == .profiles)
        let lease = try await HostWindow.take()
        defer { lease.give() }
        _ = ScreenTree.host(ProfilesSheet(), model: home.model, in: lease)
        #expect(await ScreenTree.eventuallyTrue { home.model.snapshots.taking })
    }

    // MARK: The actions

    @Test func aRootsActionsSayWhatCanBeDoneWithItsProfileAndWhyNot() async throws {
        let home = try ProfilesTestHome(["Games", "Travel", "Work"], inUse: "Work")
        defer { home.remove() }
        let actions = { (name: String) throws -> ProfileActions in
            let tree = try #require(home.model.profiles.trees.first { $0.name == name })
            return home.model.profiles.actions(for: tree)
        }
        let defaultName = VirtualMachineWords.defaultName
        #expect(try actions("Work") == ProfileActions(message: ProfileWords.inUseStays))
        #expect(try actions("Games") == ProfileActions(use: true, delete: home.made["Games"]))
        // The ordinary one is never deleted.
        #expect(try actions(defaultName) == ProfileActions(use: true))
        home.machines.choose(home.id("Games"))
        #expect(try actions("Games") == ProfileActions(message: ProfileWords.chosenStays))
        // With a choice pending, the one in use can take it back.
        #expect(try actions("Work") == ProfileActions(use: true, message: ProfileWords.inUseStays))
        #expect(try actions("Travel") == ProfileActions(use: true, delete: home.made["Travel"]))
        // No delete starts while one runs.
        home.machines.requestDelete(try #require(home.made["Travel"]))
        home.machines.confirmDelete()
        #expect(try actions(defaultName) == ProfileActions(use: true))
        home.machines.choose(home.id("Work"))
        #expect(try actions("Games") == ProfileActions(use: true))
        #expect(await ScreenTree.eventuallyTrue { !home.machines.isDeleting })
    }

    @Test func anotherProfilesSnapshotIsDeletedFromItsOwnFolderAndOnlyWhereThatFolderAllows() async throws {
        let home = try ProfilesTestHome(["Games", "Travel"])
        defer { home.remove() }
        home.others.hold(items(2, prefix: "g"), of: home.id("Games"))
        home.others.hold(items(1, prefix: "t"), of: home.id("Travel"), unfinishedRestore: true)
        home.model.sheet = .profiles
        await home.read()
        let profiles = home.model.profiles
        let games = ProfileKey(id: home.id("Games"))
        #expect(profiles.canDeleteSnapshot(of: games))
        #expect(!profiles.canDeleteSnapshot(of: ProfileKey(id: home.id("Travel"))), "a restore did not finish there")

        let held = try #require(profiles.others[games]?.items)
        let first = OtherSnapshot(profile: games, profileName: "Games", item: held[0])
        await profiles.delete(first)
        #expect(home.others.removals == [FakeProfileSnapshots.Removal(snapshot: held[0].id, machine: home.id("Games"))])
        #expect(profiles.others[games]?.items.map(\.id) == [held[1].id])
        #expect(home.model.snapshots.problem == nil)
        #expect(home.driver.log.allSatisfy { !$0.contains("delete") }, "the profile in use was touched")

        // A refusal is told in the sheet, and the snapshot stays.
        home.others.refuseDeletes(.missing)
        await profiles.delete(OtherSnapshot(profile: games, profileName: "Games", item: held[1]))
        let problem = try #require(home.model.snapshots.problem)
        #expect(problem.title == SnapshotWords.problemTitle(.delete))
        #expect(!problem.message.isEmpty && home.model.alert == nil)
        #expect(profiles.others[games]?.items.map(\.id) == [held[1].id])

        // Nothing of any profile is deleted while a profile is.
        home.machines.requestDelete(try #require(home.made["Travel"]))
        home.machines.confirmDelete()
        #expect(!profiles.canDeleteSnapshot(of: games))
        #expect(await ScreenTree.eventuallyTrue { !home.machines.isDeleting })
    }

    @Test func takeSnapshotIsARowOfTheTreeInUseAndAsksForAName() async throws {
        let home = try ProfilesTestHome(["Games"], snapshots: items(1, prefix: "mine"))
        defer { home.remove() }
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let screen = ScreenTree.host(ProfilesSheet(), model: home.model, in: lease)
        let take = { ScreenTree.element(labelled: SnapshotWords.take, in: screen.view) }
        #expect(await ScreenTree.eventuallyTrue {
            home.model.snapshots.total != nil && take()?.accessibilityTraits.contains(.notEnabled) == false
        }, "labels \(ScreenTree.labels(in: screen.view))")
        #expect(!home.model.snapshots.taking)
        #expect(take()?.accessibilityActivate() == true)
        #expect(await ScreenTree.eventuallyTrue { home.model.snapshots.taking })
    }

    @Test func aTakeThatIsRefusedIsDrawnOffWithItsReason() async throws {
        let home = try ProfilesTestHome(snapshots: items(1, prefix: "mine"))
        defer { home.remove() }
        home.driver.createRefusal = .notShutDown
        let reason = try #require(SnapshotWords.takeReason(.notShutDown))
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let screen = ScreenTree.host(ProfilesSheet(), model: home.model, in: lease)
        let take = { ScreenTree.element(labelled: SnapshotWords.take, in: screen.view) }
        #expect(await ScreenTree.eventuallyTrue { take()?.accessibilityHint == reason },
            "labels \(ScreenTree.labels(in: screen.view))")
        #expect(take()?.accessibilityTraits.contains(.notEnabled) == true)
    }

    // MARK: The screen

    @Test func theSheetDrawsTheTreesWithTheirRowsAndFooters() async throws {
        let home = try ProfilesTestHome(["Games"], snapshots: items(2, prefix: "mine"))
        defer { home.remove() }
        home.others.hold(items(4, prefix: "theirs"), of: home.id("Games"))
        let lease = try await HostWindow.take()
        defer { lease.give() }
        let screen = ScreenTree.host(ProfilesSheet(), model: home.model, in: lease)
        let showAll = ProfileWords.showAll(4)
        // Both readings are in: the one of the profile in use and the others'.
        let rows = { (prefix: String) in
            Set(ScreenTree.labels(in: screen.view).filter { $0.hasPrefix(prefix) }).count
        }
        #expect(await ScreenTree.eventuallyTrue {
            ScreenTree.element(labelled: showAll, in: screen.view) != nil && rows("mine") == 2
        }, "labels \(ScreenTree.labels(in: screen.view))")
        let labels = ScreenTree.labels(in: screen.view)
        for expected in [
            ProfileWords.otherSnapshots(of: "Games"), ProfileWords.eachHasItsOwn, SnapshotWords.spaceLink,
        ] {
            #expect(labels.contains(expected), "missing \(expected) in \(labels)")
        }
        // The profile in use comes first, and its root is a heading.
        let roots = ScreenTree.nodes(in: screen.view).filter { $0.accessibilityTraits.contains(.header) }
            .compactMap(\.accessibilityLabel)
        #expect(roots.first { $0.hasPrefix(VirtualMachineWords.defaultName) }?.contains(VirtualMachineWords.inUse) == true,
            "headings \(roots)")
        #expect(roots.contains("Games, 4 snapshots"), "headings \(roots)")
        // Folded: one of the other profile's four, then all of them.
        #expect(rows("theirs") == 1, "labels \(labels)")
        let button = try #require(ScreenTree.element(labelled: showAll, in: screen.view))
        #expect(button.accessibilityActivate())
        #expect(await ScreenTree.eventuallyTrue { rows("theirs") == 4 },
            "labels \(ScreenTree.labels(in: screen.view))")
    }
}
