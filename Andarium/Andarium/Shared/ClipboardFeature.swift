// SPDX-License-Identifier: GPL-2.0-or-later

/// What this version offers of the clipboard. The card that sends this device's text to Android needs none of it.
enum ClipboardFeature {
    /// Whether automatic clipboard sync is offered: the Clipboard switch on Home and what it governs. While false the
    /// switch is not shown and its stored value is not read.
    static let automaticSyncOffered = false
    /// Whether Android's copies are written to this device while automatic sync is not offered.
    static let androidCopiesWithoutSync = false
}
