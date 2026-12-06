// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import SwiftUI
import Testing
import UIKit
@testable import Andarium

/// The card that asks about a screen reader, on the places a folding iPhone
/// gives it: at the largest ordinary text size, in both width classes and
/// with either title, every text and answer of it lies inside the place the
/// card keeps to, the half where the display is bent and the window
/// otherwise. A card that did not fit would need a scroll view
/// (`ScreenReaderCard`); none does, and this keeps it so.
@MainActor
@Suite(.serialized)
struct ScreenReaderCardPlaceTests {
    struct Setup: Sendable, CustomStringConvertible {
        var pose: FoldSessionHostingTests.Pose
        var regular: Bool
        var recorded: Bool
        var description: String { "\(pose), \(regular ? "regular" : "compact") width, \(recorded ? "generic" : "TalkBack") title" }
    }

    private static let host = HostDevice(
        name: "iPad", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]), freeStorageBytes: 40_000_000_000
    )
    private static let system = SystemInfo(
        version: "17", release: "r2", kernel: "Linux 6.18", architecture: "arm64, 4 KiB pages", appVersion: "1")
    private static let reader = "com.example.reader/com.example.reader.Service"

    static let setups: [Setup] = FoldSessionHostingTests.Pose.allCases.flatMap { pose in
        [false, true].flatMap { regular in [false, true].map { Setup(pose: pose, regular: regular, recorded: $0) } }
    }

    @Test(arguments: setups)
    func theCardLiesInsideItsPlaceAtTheLargestOrdinaryTextSize(_ setup: Setup) async throws {
        for size in [DynamicTypeSize.large, .xxxLarge] {
            let model = AppModel(
                guest: Guest.fresh(on: Self.host), host: Self.host, system: Self.system, capabilities: .device,
                createRequirementBytes: 1)
            model.fold = setup.pose.reading
            if setup.recorded {
                model.guest?.screenReader = ScreenReaderChoices(lastReaders: [Self.reader])
            }
            #expect(model.screenReaderCardTitle == ScreenReaderWords.askTitle(offeringOwnReader: setup.recorded))
            let lease = try await HostWindow.take()
            defer { lease.give() }
            let container = UIViewController()
            lease.window.rootViewController = container
            let host = UIHostingController(
                rootView: ScreenReaderCard(card: .ask).environment(model).environment(\.dynamicTypeSize, size)
                    .environment(\.horizontalSizeClass, setup.regular ? .regular : .compact))
            host.safeAreaRegions = []
            container.addChild(host)
            let holder = UIView(frame: setup.pose.reading.window)
            container.view.addSubview(holder)
            host.view.frame = holder.bounds
            holder.addSubview(host.view)
            host.didMove(toParent: container)
            defer {
                host.willMove(toParent: nil)
                host.view.removeFromSuperview()
                host.removeFromParent()
                holder.removeFromSuperview()
            }
            try await Task.sleep(for: .milliseconds(700))
            host.view.layoutIfNeeded()
            let place = FoldHalves(setup.pose.reading)?.card ?? setup.pose.reading.window
            let shown = FoldSessionHostingTests.labelled(in: host.view, relativeTo: holder)
            for answer in [ScreenReaderWords.turnOn, ScreenReaderWords.notNow, ScreenReaderWords.dontAskAgain] {
                #expect(shown.contains { $0.label == answer }, "\(setup), \(size): no \(answer) among \(shown.map(\.label))")
            }
            for text in shown where text.frame.width > 1 {
                #expect(place.insetBy(dx: -1, dy: -1).contains(text.frame),
                        "\(setup), \(size): \(text.label) is at \(text.frame), outside \(place)")
            }
        }
    }
}
