// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// The words the clipboard feature shows. They live here, in one place, so
/// that the owner's wording lands in one file: the Home row's two lines. The
/// failure notice and the paste confirmation have their slots in the clipboard's
/// host table and no words yet.
enum ClipboardWords {
    static let title = String(localized: "Clipboard")
    static let detail = String(localized: "Copy and paste text between Android and this device.")
}
