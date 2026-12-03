// SPDX-License-Identifier: GPL-2.0-or-later

import CryptoKit
import Foundation
import Testing
@testable import AndariumCore

/// Vectors for the key store's files and derivations. They come from code
/// independent of the Swift (hashlib and hmac, a small P-256 and an AES-GCM
/// of another library), so a mistake common to the code and its tests shows.
private enum Vector {
    static let store = "01234567-89ab-4cde-8f01-23456789abcd"
    static let storeBytes = hex("0123456789ab4cde8f0123456789abcd")
    static let storeTag = hex("01c5ae875d885885")
    static let generation: UInt32 = 3
    static let code = Data((0..<15).map { UInt8(0x10 + $0) })
    static let master = Data((0..<32).map { UInt8(0x20 + $0) })
    static let nonce = Data((0..<12).map { UInt8(0xa0 + $0) })
    static let keyID = Data((0..<16).map { UInt8(0x50 + $0) })
    static let publicKey = Data([4]) + Data((1...64).map { UInt8($0) })

    static let recoveryKey = hex("7d935ba82ac5acbda462f754ed404f42463036e58f6afc00cf80846f92f8a76d")
    static let escrowScalar = hex("5237e818e2004b6ff353633035361c8958a009ce8c841c3a65eef9ed4310f982")
    static let escrowPublic = hex(
        "0457ff239811f4e5a00cbb19483d49aee73f9c1744af3590916c3d7bb6d568dc69c9e22d78746edf814203c78fd22cdc6619f4613c45db56075a0df58e25b64325")
    static let keymintRoot = hex("a7d6d14a31f8e56467bb948655bd0285daaf39512c398d9b4639e9d0e0e08742")
    static let biometricAssert = hex("7d0ca0894e6f4fa1d0096b6f13c88af339960415a69c27ef790b6c4cacf09eec")
    static let weaver = hex("a47ca5aed7b020b3e0a738bf3871f0a2d82a7abb292695ecd230810717a7116b")
    static let sealHeader = hex(
        "4b4e4b532d5345414c010123456789ab4cde8f0123456789abcd03000000505152535455565758595a5b5c5d5e5f0ed3a6ab957ff6f59a9630a473d31a7d04fcb46548b89016196980c7e96584f6"
    )
    static let recoveryHeader = hex("4b4e4b532d52435652010123456789ab4cde8f0123456789abcd03000000")
    static let recoveryFile = hex(
        "4b4e4b532d52435652010123456789ab4cde8f0123456789abcd03000000a0a1a2a3a4a5a6a7a8a9aaab06fcb5ac4a721aeb93ebeae3078e5721e11168c885b83ab70b4273436b4de6d15efb22c4fe0b13eec7db2c4a7a00af82"
    )

    static func hex(_ text: String) -> Data { KeyStoreHex.decode(text)! }
}

struct KeyStoreFormatsTests {
    @Test func theStoreTagIsTheFirstEightBytesOfTheHashOfTheSixteenRawBytes() {
        #expect(KeyStoreName.storeBytes(Vector.store) == Vector.storeBytes)
        #expect(KeyStoreName.storeID(Vector.storeBytes) == Vector.store)
        #expect(KeyStoreName.storeTag(Vector.store) == Vector.storeTag)
        #expect(KeyStoreName.storeTagHex(Vector.store) == "01c5ae875d885885")
        #expect(KeyStoreName.storeBytes("01234567-89AB-4CDE-8F01-23456789ABCD") == nil)
        #expect(KeyStoreName.storeBytes("0123456789ab4cde8f0123456789abcd") == nil)
    }

    @Test func aNewStoreIDIsAVersionFourVariantOneUUIDInLowerCase() {
        let id = KeyStoreName.newStoreID(KeyStoreEntropy { Data(repeating: 0xff, count: $0) })
        #expect(KeyStoreName.isStoreID(id) && id == "ffffffff-ffff-4fff-bfff-ffffffffffff")
        let zero = KeyStoreName.newStoreID(KeyStoreEntropy { Data(count: $0) })
        #expect(zero == "00000000-0000-4000-8000-000000000000")
    }

    @Test func aSealedFileHeaderIs78BytesInTheStatedLayout() {
        let header = KeyFileHeader.sealedOrCode(
            .sealed, store: Vector.storeBytes, generation: Vector.generation, keyID: Vector.keyID,
            publicKey: Vector.publicKey)
        #expect(header.encoded() == Vector.sealHeader)
        #expect(header.encoded().count == 78 && header.length == 78)
        #expect(KeyFileHeader.parse(Vector.sealHeader) == header)
        let code = KeyFileHeader.sealedOrCode(
            .code, store: Vector.storeBytes, generation: Vector.generation, keyID: Vector.keyID,
            publicKey: Vector.publicKey)
        #expect(code.encoded().prefix(9) == Data("KNKS-CODE".utf8))
        #expect(code.encoded().dropFirst(9) == Vector.sealHeader.dropFirst(9))
    }

    @Test func aRecoveryHeaderIs30BytesAndTheFileMatchesAnIndependentAESGCM() throws {
        let header = KeyFileHeader(kind: .recovery, store: Vector.storeBytes, generation: Vector.generation)
        #expect(header.encoded() == Vector.recoveryHeader && header.length == 30)
        let file = try KeyStoreRecoveryFile.file(
            master: Vector.master, code: Vector.code, store: Vector.storeBytes, generation: Vector.generation,
            nonce: Vector.nonce)
        #expect(file == Vector.recoveryFile)
        #expect(file.count == 30 + 12 + 32 + 16)
        #expect(KeyStoreRecoveryFile.open(file: file, code: Vector.code) == Vector.master)
    }

    @Test func theIdentityIsReadFromTheFirstBytesAlone() {
        #expect(
            KeyFileHeader.identity(of: Vector.sealHeader.prefix(30))
                == KeyFileHeader.Identity(kind: .sealed, store: Vector.store, generation: 3))
        #expect(
            KeyFileHeader.identity(of: Vector.recoveryHeader)
                == KeyFileHeader.Identity(kind: .recovery, store: Vector.store, generation: 3))
        #expect(KeyFileHeader.identity(of: Vector.sealHeader.prefix(29)) == nil)
        var other = Vector.sealHeader
        other[9] = 2
        #expect(KeyFileHeader.identity(of: other) == nil)
        other = Vector.sealHeader
        other[0] = 0x4c
        #expect(KeyFileHeader.identity(of: other) == nil)
        // A sealed header cut before the key id and digest does not parse whole.
        #expect(KeyFileHeader.parse(Vector.sealHeader.prefix(60)) == nil)
    }

    @Test func aRecoveryFileOpensOnlyWithItsCodeItsHeaderAndItsBytes() throws {
        let file = Vector.recoveryFile
        #expect(KeyStoreRecoveryFile.open(file: file, code: Vector.code) == Vector.master)
        var wrong = Vector.code
        wrong[14] ^= 1
        #expect(KeyStoreRecoveryFile.open(file: file, code: wrong) == nil)
        // The header is authenticated: another generation's header over the same body is refused.
        var moved = file
        moved[26] = 4
        #expect(KeyStoreRecoveryFile.open(file: moved, code: Vector.code) == nil)
        // Every other byte of the body counts: nonce, ciphertext and tag.
        for index in stride(from: 30, to: file.count, by: 7) {
            var damaged = file
            damaged[index] ^= 0x80
            #expect(KeyStoreRecoveryFile.open(file: damaged, code: Vector.code) == nil, "byte \(index)")
        }
        #expect(KeyStoreRecoveryFile.open(file: file.dropLast(), code: Vector.code) == nil)
        #expect(KeyStoreRecoveryFile.open(file: file + Data([0]), code: Vector.code) == nil)
        #expect(file.count == KeyStoreRecoveryFile.fileLength)
        #expect(KeyStoreRecoveryFile.open(file: Vector.sealHeader, code: Vector.code) == nil)
    }

    @Test func theRecoveryKeyAndTheEscrowKeyComeFromTheCodeWithDistinctInfoAndTheStoresSalt() {
        let key = KeyStoreRecoveryFile.recoveryKey(code: Vector.code, store: Vector.storeBytes, generation: Vector.generation)
        #expect(key.withUnsafeBytes { Data($0) } == Vector.recoveryKey)
        let other = KeyStoreRecoveryFile.recoveryKey(code: Vector.code, store: Vector.storeBytes, generation: 4)
        #expect(other.withUnsafeBytes { Data($0) } != Vector.recoveryKey)
        let escrow = KeyStoreRecoveryFile.escrowScalar(code: Vector.code, store: Vector.storeBytes, generation: Vector.generation)
        #expect(escrow?.counter == 0 && escrow?.scalar == Vector.escrowScalar)
        #expect(
            KeyStoreRecoveryFile.escrowPublicKey(code: Vector.code, store: Vector.storeBytes, generation: Vector.generation)
                == Vector.escrowPublic)
    }

    @Test func theEscrowScalarIsTheFirstCounterWhoseOutputIsBetweenOneAndTheOrderMinusOne() throws {
        func plusOne(_ data: Data) -> Data {
            var bytes = [UInt8](data)
            var index = bytes.count - 1
            while index >= 0 {
                bytes[index] &+= 1
                if bytes[index] != 0 { break }
                index -= 1
            }
            return Data(bytes)
        }
        func minusOne(_ data: Data) -> Data {
            var bytes = [UInt8](data)
            var index = bytes.count - 1
            while bytes[index] == 0 { bytes[index] = 0xff; index -= 1 }
            bytes[index] -= 1
            return Data(bytes)
        }
        let valid = Data(repeating: 0x11, count: 32)
        let order = KeyStoreRecoveryFile.order
        // Zero, the order, above it and all-ones are not scalars; the next one is.
        let candidates = [Data(count: 32), order, plusOne(order), Data(repeating: 0xff, count: 32), valid]
        let found = KeyStoreRecoveryFile.firstScalar { counter in candidates[Int(counter)] }
        #expect(found?.counter == 4 && found?.scalar == valid)
        // The ends are in: 1 and the order minus one.
        #expect(KeyStoreRecoveryFile.isValidScalar(Data(count: 31) + Data([1])))
        #expect(KeyStoreRecoveryFile.isValidScalar(minusOne(order)))
        #expect(!KeyStoreRecoveryFile.isValidScalar(order))
        #expect(!KeyStoreRecoveryFile.isValidScalar(Data(count: 32)))
        #expect(!KeyStoreRecoveryFile.isValidScalar(Data(count: 31)))
        // No counter gives one: the derivation fails (never, with a real hash).
        #expect(KeyStoreRecoveryFile.firstScalar { _ in Data(count: 32) } == nil)
    }

    @Test func theGuestsKeysDifferByLabelGenerationAndStore() {
        func key(_ label: KeyStoreGuestKeys.Label, master: Data = Vector.master, generation: UInt32 = Vector.generation, tag: Data = Vector.storeTag)
            -> Data
        {
            KeyStoreGuestKeys.derive(label, master: master, generation: generation, storeTag: tag)
        }
        #expect(key(.keymintRoot) == Vector.keymintRoot)
        #expect(key(.biometricAssert) == Vector.biometricAssert)
        #expect(key(.weaver) == Vector.weaver)
        #expect(key(.keymintRoot, generation: 4) != Vector.keymintRoot)
        #expect(key(.keymintRoot, tag: Data(repeating: 1, count: 8)) != Vector.keymintRoot)
        #expect(key(.keymintRoot, master: Data(repeating: 1, count: 32)) != Vector.keymintRoot)
    }

    @Test func fileNamesCarryTheStoreTagTheGenerationAndTheKeyID() {
        let sealed = KeyStoreName.sealedFile(
            storeTag: "01c5ae875d885885", generation: 3, keyID: String(repeating: "5", count: 32), fileID: "a1b2c3d4")
        #expect(sealed == "keystore-01c5ae875d885885-g3-55555555555555555555555555555555-a1b2c3d4.sealed")
        #expect(
            KeyStoreName.identity(ofFileNamed: sealed)
                == KeyStoreName.FileIdentity(storeTag: "01c5ae875d885885", generation: 3, kind: .sealed))
        let code = KeyStoreName.codeFile(
            storeTag: "01c5ae875d885885", generation: 12, keyID: String(repeating: "5", count: 32), fileID: "a1b2c3d4")
        #expect(KeyStoreName.identity(ofFileNamed: code)?.kind == .code)
        let recovery = KeyStoreName.recoveryFile(storeTag: "01c5ae875d885885", generation: 3)
        #expect(recovery == "keystore-01c5ae875d885885-g3.recovery")
        #expect(KeyStoreName.identity(ofFileNamed: recovery)?.kind == .recovery)
        for bad in [
            "keystore-01c5ae875d885885-g0.recovery", "keystore-01c5ae875d885885-g03.recovery",
            "keystore-01C5AE875D885885-g3.recovery", "keystore-01c5ae875d88588-g3.recovery",
            "keystore-01c5ae875d885885-g3.sealed", "keystore.json", "keystore-journal.json",
            sealed + ".tmp-0123456789abcdef", "prefix-" + sealed,
        ] {
            #expect(KeyStoreName.identity(ofFileNamed: bad) == nil, "\(bad)")
        }
    }

    @Test func chipTagsStartWithTheStoresPrefixSoOneListingFindsAllOfThem() {
        let tag = KeyStoreName.chipTag(bundleID: "app.id", store: Vector.store, generation: 3, role: .seal, keyID: "abcd")
        #expect(tag == "app.id.keystore.\(Vector.store).g3.seal.abcd")
        #expect(tag.hasPrefix(KeyStoreName.chipPrefix(bundleID: "app.id", store: Vector.store)))
        #expect(!tag.hasPrefix(KeyStoreName.chipPrefix(bundleID: "app.id", store: "11111111-1111-4111-8111-111111111111")))
    }

    @Test func temporaryNamesAreOnlyTheKeyStoreFilesAndTheRecordsOwn() {
        #expect(KeyStoreName.isTemporary("keystore.json.tmp-0123456789abcdef"))
        #expect(KeyStoreName.isTemporary("keystore-journal.json.tmp-0123456789abcdef"))
        #expect(KeyStoreName.isTemporary("instance.json.tmp-0123456789abcdef"))
        #expect(!KeyStoreName.isTemporary("keystore.json"))
        #expect(!KeyStoreName.isTemporary("data.img.tmp-0123456789abcdef"))
    }

    @Test func theIndexAndTheJournalRoundTripAndRefuseWhatIsNotOfTheirVersion() throws {
        var index = KeyStoreIndex.born(store: Vector.store)
        index.generations = [
            KeyStoreIndex.Generation(
                generation: 1, seal: .init(tag: "t.seal", publicKeySHA256: "aa"), pin: nil, code: nil, sealedFile: "s",
                codeFile: nil, recoveryFile: "r", escrowPublicKey: "04")
        ]
        #expect(KeyStoreIndex.decode(try index.encoded()) == index)
        var future = index
        future.version = 2
        #expect(KeyStoreIndex.decode(try future.encoded()) == nil)
        var beyond = index
        beyond.generations[0].generation = 2
        #expect(KeyStoreIndex.decode(try beyond.encoded()) == nil, "a generation not yet handed out")
        var twice = index
        twice.generations.append(index.generations[0])
        #expect(KeyStoreIndex.decode(try twice.encoded()) == nil)
        #expect(KeyStoreIndex.decode(Data("{}".utf8)) == nil)

        let journal = KeyStoreJournal(
            op: .reseal, id: "0123456789abcdef", store: Vector.store, generation: 1, owned: [.index, .file("a")],
            refs: [.chipKey("c")], retire: [.snapshot("x")], snapshot: .init(id: "i", name: "n"),
            target: index.generations[0], stores: [Vector.store])
        #expect(KeyStoreJournal.decode(try journal.encoded()) == journal)
        var other = journal
        other.schema = 2
        #expect(KeyStoreJournal.decode(try other.encoded()) == nil)
        other = journal
        other.id = "xyz"
        #expect(KeyStoreJournal.decode(try other.encoded()) == nil)
    }
}
