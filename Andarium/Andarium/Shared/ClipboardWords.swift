// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// The words the clipboard feature shows. They live here, in one place, so
/// that the owner's wording lands in one file: the Home row's two lines, and the
/// two notices over the session (`ClipboardNotice.swift`).
enum ClipboardWords {
    static let title = String(localized: "Clipboard")
    static let detail = String(localized: "Copy and paste text between Android and this device.")
    static let pasteFailed = String(
        localized: "Couldn\u{2019}t paste into Android.",
        comment: "Short notice over Android when a paste from this device could not be made. A one-line sentence.")
    static let pasteSent = String(
        localized: "Copied to Android.",
        comment: "Short notice over Android after the Paste button in Settings sent this device\u{2019}s text to Android\u{2019}s clipboard. A one-line sentence.")
}
