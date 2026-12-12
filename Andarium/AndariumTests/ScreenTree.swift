// SPDX-License-Identifier: GPL-2.0-or-later

import SwiftUI
import UIKit
@testable import Andarium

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

    /// A control VoiceOver reaches by `label`. Before iOS 27 a bar hosts its button in a view that has the label
    /// too and is no accessibility element, ahead of the button; that view never says the button is dimmed.
    static func control(labelled label: String, in node: NSObject) -> NSObject? {
        nodes(in: node).first { $0.accessibilityLabel == label && ($0.isAccessibilityElement || $0 is UIControl) }
    }

    /// The double tap on `node`. Before iOS 27 UIKit's view for an alert's or a dialog's button declines the
    /// activation and VoiceOver then taps the button where it is; a hosted test has no finger, so the button's
    /// action runs once the alert has gone, as a tap makes UIKit run it.
    static func activate(_ node: NSObject, over top: UIViewController) -> Bool {
        if node.accessibilityActivate() { return true }
        guard #unavailable(iOS 27.0), let alert = top as? UIAlertController,
            let title = node.accessibilityLabel,
            let action = alert.actions.first(where: { $0.title == title }),
            let handler = action.value(forKey: "handler") as AnyObject? else { return false }
        alert.dismiss(animated: false) {
            unsafeBitCast(handler, to: (@convention(block) (UIAlertAction) -> Void).self)(action)
        }
        return true
    }

    /// The custom action `name` of a card's element. A card's words and its button are one element: from iOS 27
    /// the button is read with the words, before it is a custom action of that element.
    static func actionNamed(_ name: String, of node: NSObject) -> UIAccessibilityCustomAction? {
        node.accessibilityCustomActions?.first { $0.name == name }
    }

    /// The double tap on a card's button `name`.
    static func press(_ name: String, on card: NSObject) -> Bool {
        if let action = actionNamed(name, of: card) { return action.actionHandler?(action) ?? false }
        return card.accessibilityActivate()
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

    /// Scrolls the first scrolling view under `root` that has more below it by a page, as a person reaches the
    /// rest of a list; false at its end.
    static func scrollAPage(in root: UIView) -> Bool {
        for scroller in nodes(in: root).compactMap({ $0 as? UIScrollView }) {
            let end = scroller.contentSize.height + scroller.adjustedContentInset.bottom - scroller.bounds.height
            guard scroller.contentOffset.y < end - 1 else { continue }
            let next = min(scroller.contentOffset.y + scroller.bounds.height * 0.8, end)
            scroller.setContentOffset(CGPoint(x: scroller.contentOffset.x, y: next), animated: false)
            return true
        }
        return false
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
