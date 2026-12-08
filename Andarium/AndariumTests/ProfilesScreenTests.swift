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
