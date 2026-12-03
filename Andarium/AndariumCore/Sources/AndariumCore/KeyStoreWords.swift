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

    // Repair over files it cannot size or inspect (not in the design's list; DRAFT).
    public static let existingFilesUnusableBody =
        "The virtual machine's files can't be read as they are, so new settings were not written. Nothing was changed."

    // Repair on settings that are there already (not in the design's list).
    public static let settingsExistBody = "This virtual machine's settings are already here."

    // What the person reads when a key store operation ends without its effect (DRAFT).
    /// The name of the snapshot a lock takes first.
    public static let snapshotBeforeLocking = "Before locking keys"
    public static let operationUnfinished = "The last change to the virtual machine's keys is not finished."
    public static let wrongCode = "That recovery code does not open this virtual machine's keys."
    public static let keysNotChecked = "The new keys could not be checked, so nothing was changed."
    public static let needsCode = "Enter the recovery code to use this virtual machine's keys on this device."
    public static let keyFilesWithoutIndex = "Keys of an earlier setup are in the folder, but their index is missing."
    public static let keyStoreDamaged = "The virtual machine's key files are damaged."
    /// What a record's lock reads as when it is of a kind this version does not know.
    public static let keyStoreOfUnknownKind = "This virtual machine's key store is of a kind Andarium does not know."

    /// The title and body of the refusal the application shows at Set Up.
    public static func words(for refusal: SetUpRefusal) -> (title: String, body: String) {
        switch refusal {
        case .incompleteStorage: (incompleteTitle, incompleteBody)
        case .unreadableFolder: (unreadableTitle, unreadableBody)
        case .firstReleaseDisk: (earlierVersionTitle, earlierVersionBody)
        }
    }
}
