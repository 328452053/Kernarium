// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation
import QuartzCore

/// Lets the application commit a display update before the debugger can stop
/// the process. A display link fires before drawing, so wait through its
/// first update and resume at the following callback.
@MainActor
final class JitDisplayFrame: NSObject {
    private let continuation: CheckedContinuation<Void, Never>
    private var sawFirstCallback = false

    private init(continuation: CheckedContinuation<Void, Never>) {
        self.continuation = continuation
    }

    static func wait() async {
        await withCheckedContinuation { continuation in
            let frame = JitDisplayFrame(continuation: continuation)
            let link = CADisplayLink(target: frame, selector: #selector(frame.tick(_:)))
            link.add(to: .main, forMode: .common)
        }
    }

    @objc private func tick(_ link: CADisplayLink) {
        guard sawFirstCallback else {
            sawFirstCallback = true
            return
        }
        link.invalidate()
        continuation.resume()
    }
}
