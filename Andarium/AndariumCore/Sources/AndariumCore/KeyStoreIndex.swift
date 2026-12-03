// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// `keystore.json`: the store, the next generation to hand out,
/// and what each generation names. There is no "current" field: the disk's
/// record says which generation its blobs use. Replaced atomically and
/// durably; every other key file is created once and never overwritten.
struct KeyStoreIndex: Codable, Equatable, Sendable {
    static let version = 1

    /// A chip key the generation names: its tag and the SHA-256 of its public key.
    struct Role: Codable, Equatable, Sendable {
        var tag: String
        var publicKeySHA256: String
    }

    /// One generation. A role or a file is nil when the index was rebuilt
    /// from the recovery file and no key has been made for it yet.
    struct Generation: Codable, Equatable, Sendable {
        var generation: Int
        var seal: Role?
        var pin: Role?
        var code: Role?
        var sealedFile: String?
        var codeFile: String?
        var recoveryFile: String
        /// The escrow public key E, 65 bytes in hex.
        var escrowPublicKey: String

        func role(_ role: ChipRole) -> Role? {
            switch role {
            case .seal: seal
            case .pin: pin
            case .code: code
            }
        }

        /// Whether this entry names the same tags and files as `other`: what a
        /// re-seal's commit test compares.
        func hasNames(of other: Generation) -> Bool {
            generation == other.generation && seal?.tag == other.seal?.tag && pin?.tag == other.pin?.tag
                && code?.tag == other.code?.tag && sealedFile == other.sealedFile && codeFile == other.codeFile
                && recoveryFile == other.recoveryFile
        }

        mutating func set(_ role: ChipRole, _ value: Role?) {
            switch role {
            case .seal: seal = value
            case .pin: pin = value
            case .code: code = value
            }
        }
    }

    var version = Self.version
    var store: String
    var nextGeneration: Int
    var generations: [Generation]

    func entry(_ generation: Int) -> Generation? {
        generations.first { $0.generation == generation }
    }

    /// A new store with nothing yet in it: the first generation is handed out.
    static func born(store: String) -> KeyStoreIndex {
        KeyStoreIndex(store: store, nextGeneration: 2, generations: [])
    }

    func encoded() throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        return try encoder.encode(self)
    }

    /// The index in `data`, or nil when it is not one of this version.
    static func decode(_ data: Data) -> KeyStoreIndex? {
        guard let index = try? JSONDecoder().decode(KeyStoreIndex.self, from: data),
            index.version == Self.version, KeyStoreName.isStoreID(index.store), index.nextGeneration >= 1,
            Set(index.generations.map(\.generation)).count == index.generations.count,
            index.generations.allSatisfy({ $0.generation >= 1 && $0.generation < index.nextGeneration })
        else { return nil }
        return index
    }
}

/// `keystore-journal.json`: the one operation under way.
///
/// `owned` is every object this attempt creates, written before the object
/// exists, in the order they are made; `refs` is what it uses and did not
/// create, which no recovery step ever deletes; `retire` is what becomes unused
/// once the commit holds, deleted only after it.
struct KeyStoreJournal: Codable, Equatable, Sendable {
    enum Operation: String, Codable, Sendable {
        case lock, reseal, erase
    }

    struct Object: Codable, Hashable, Sendable {
        enum Kind: String, Codable, Sendable {
            /// `keystore.json`.
            case index
            /// A key file, by name.
            case file
            /// A chip key, by tag.
            case chipKey
            /// A snapshot, by id.
            case snapshot
        }

        var kind: Kind
        var name: String

        static let index = Object(kind: .index, name: KeyStoreName.indexFile)
        static func file(_ name: String) -> Object { Object(kind: .file, name: name) }
        static func chipKey(_ tag: String) -> Object { Object(kind: .chipKey, name: tag) }
        static func snapshot(_ id: String) -> Object { Object(kind: .snapshot, name: id) }
    }

    /// The snapshot a lock takes first, named before the journal is written.
    struct SnapshotPlan: Codable, Equatable, Sendable {
        var id: String
        var name: String
    }

    var schema = 1
    var op: Operation
    /// A random id: the suffix of the temporary files this attempt writes.
    var id: String
    /// The store and generation the attempt is about. An erase names every
    /// store it deletes the chip keys of, in `stores`, and generation 0.
    var store: String?
    var generation: Int
    var owned: [Object]
    var refs: [Object]
    var retire: [Object]
    var snapshot: SnapshotPlan?
    /// A re-seal's commit test: the generation entry `keystore.json` holds
    /// once the attempt took effect.
    var target: KeyStoreIndex.Generation?
    var stores: [String]

    init(
        op: Operation, id: String, store: String?, generation: Int, owned: [Object] = [], refs: [Object] = [],
        retire: [Object] = [], snapshot: SnapshotPlan? = nil, target: KeyStoreIndex.Generation? = nil,
        stores: [String] = []
    ) {
        self.op = op
        self.id = id
        self.store = store
        self.generation = generation
        self.owned = owned
        self.refs = refs
        self.retire = retire
        self.snapshot = snapshot
        self.target = target
        self.stores = stores
    }

    func encoded() throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        return try encoder.encode(self)
    }

    /// Nothing is listed twice, and nothing the attempt creates is also
    /// something it uses or gives up, or is used and given up at once.
    var objectsAreDisjoint: Bool {
        let owned = Set(self.owned), refs = Set(self.refs), retire = Set(self.retire)
        return owned.count == self.owned.count && refs.count == self.refs.count && retire.count == self.retire.count
            && owned.isDisjoint(with: refs) && owned.isDisjoint(with: retire) && refs.isDisjoint(with: retire)
    }

    static func decode(_ data: Data) -> KeyStoreJournal? {
        guard let journal = try? JSONDecoder().decode(KeyStoreJournal.self, from: data), journal.schema == 1,
            journal.id.range(of: "^[0-9a-f]{16}$", options: .regularExpression) != nil
        else { return nil }
        return journal
    }
}
