// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// The role of a chip key of a generation. The role decides
/// the key's access rule where the keys are made; this file knows no rule.
enum ChipRole: String, CaseIterable, Codable, Sendable {
    /// Opens the sealed file at each start.
    case seal
    /// Opens the Weaver slots, by agreement inside the chip.
    case pin
    /// Opens the code file at each view, behind the device owner's check.
    case code
}

/// Why a chip call did not give its answer. Only `absent` is a definite
/// answer about the key; every other error says nothing about it.
enum ChipKeyError: Error, Equatable, Sendable {
    /// No key has the tag, or its public key is not the one that was asked for.
    case absent
    /// The keychain is locked until the device's first unlock.
    case notYetAvailable
    /// Any other `OSStatus`.
    case failed(Int32)
    /// A key is already there under the tag.
    case exists
}

/// The device's Secure Enclave keys the key store uses, as one seam. The
/// application's implementation is the keychain's; a test's is software
/// (`SoftChipKeys`). Every call may block, so none runs on the main thread.
protocol ChipKeys: Sendable {
    /// Makes the key for `tag` and returns its public key (X9.63, 65 bytes).
    /// A key already under the tag is `ChipKeyError.exists`.
    func makeKey(tag: String, role: ChipRole) throws -> Data

    /// The public key of the key under `tag`, or nil when none is there.
    func publicKey(tag: String) throws -> Data?

    /// Deletes the key under `tag`. A tag with no key is not an error.
    func deleteKey(tag: String) throws

    /// The tags of the app's keys that start with `prefix`.
    func tags(withPrefix prefix: String) throws -> [String]

    /// ECIES (`eciesEncryptionCofactorVariableIVX963SHA256AESGCM`) of `plaintext`
    /// to a public key. No key of the chip is used, so no check is asked.
    func encrypt(_ plaintext: Data, to publicKey: Data) throws -> Data

    /// The plaintext of an ECIES ciphertext made for the key under `tag`.
    func decrypt(_ ciphertext: Data, tag: String) throws -> Data
}
