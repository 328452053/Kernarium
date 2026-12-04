// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore

/// What Settings' Paste control talks to in the Simulator preview (`-screen settings-clipboard`): the control is the
/// system's and a tap on it loads nothing here, since no guest runs.
@MainActor
final class PreviewClipboardPasting: ClipboardPasting {
    func pasteControlActivated() -> Int? { nil }
    func pasteControlLoading(cancel: @escaping () -> Void) {}
    func pasteControlLoaded(tapNo: Int, body: ClipboardFrame.Body?) {}
}
