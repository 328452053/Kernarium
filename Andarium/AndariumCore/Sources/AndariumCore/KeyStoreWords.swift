// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// The words of the key store's screens, in one place (DRAFT: the owner's call
/// decides each of them, and a language pass follows before they are
/// localized). They are plain strings, not `String(localized:)`, until then.
public enum KeyStoreWords {
    // T22: the virtual machine's data is here and its settings are missing.
    public static let incompleteTitle = "Virtual Machine Settings Missing"
    public static let incompleteBody =
        "The virtual machine's data is here, but its settings are missing. Repair keeps the data and writes new settings."
    public static let repairButton = "Repair"
    public static let eraseButton = "Erase Virtual Machine"
    public static let notNowButton = "Not Now"

    // T22b: the folder cannot be listed.
    public static let unreadableTitle = "Virtual Machine Folder Unreadable"
    public static let unreadableBody = "The virtual machine's folder can't be read right now. Nothing was changed."
    public static let tryAgainButton = "Try Again"

    // T22c: a disk of the first release is in the folder.
    public static let earlierVersionTitle = "Virtual Machine from an Earlier Version"
    public static let earlierVersionBody =
        "This virtual machine was made by an earlier version and can't be started by this one. Erase it to set up a new one, or copy it off first with the Files app."

    // The busy overlay and the failure alert of Repair (not in the design's list).
    public static let repairingTitle = "Repairing virtual machine"
    public static let repairingDetail = "Writing new settings for the virtual machine's data."
    public static let repairFailure = "The virtual machine could not be repaired"

    // A removal the guard refused (a programming error, never shown to the person).
    public static let removalRefused = "A file of the virtual machine was not removed."

    // Repair on settings that are there already (not in the design's list).
    public static let settingsExistBody = "This virtual machine's settings are already here."

    /// The title and body of the refusal the application shows at Set Up.
    public static func words(for refusal: SetUpRefusal) -> (title: String, body: String) {
        switch refusal {
        case .incompleteStorage: (incompleteTitle, incompleteBody)
        case .unreadableFolder: (unreadableTitle, unreadableBody)
        case .firstReleaseDisk: (earlierVersionTitle, earlierVersionBody)
        }
    }
}
