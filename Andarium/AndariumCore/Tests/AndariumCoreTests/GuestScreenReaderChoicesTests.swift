// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation
import Testing

@testable import AndariumCore

/// What a guest remembers of Android's screen reader: that the card that
/// offers TalkBack was declined for good, and the other reader last on. Both
/// are empty for a new guest and for one stored before they existed, survive a
/// round trip beside the other choices, are read leniently, and go with the
/// guest's data.
struct GuestScreenReaderChoicesTests {
    private let reader = "com.example.reader/com.example.reader.ReaderService"

    private func guest() -> Guest { Guest(cores: 4, memoryMiB: 3072, capacityGiB: 16) }

    @Test func aGuestStoredBeforeTheChoicesExistedRemembersNothing() throws {
        let stored = Data(
            "{\"cores\":4,\"memoryMiB\":3072,\"capacityGiB\":16,\"microphone\":false,\"includeInBackups\":false}".utf8)
        let loaded = try JSONDecoder().decode(Guest.self, from: stored)
        #expect(loaded.screenReader == ScreenReaderChoices() && loaded.screenReader.isEmpty)
        #expect(!loaded.screenReader.cardDeclined && loaded.screenReader.lastReader == nil)
        #expect(guest().screenReader.isEmpty)
    }

    @Test func theChoicesSurviveAStoreAndLoadBesideTheOthers() throws {
        var original = guest()
        original.screenReader.cardDeclined = true
        original.screenReader.lastReader = reader
        original.clipboard = true
        let again = try JSONDecoder().decode(Guest.self, from: JSONEncoder().encode(original))
        #expect(again == original)
        #expect(again.screenReader.cardDeclined && again.screenReader.lastReader == reader && again.clipboard)
        #expect(!again.bluetooth && !again.camera)
        // One choice does not move the other.
        var declined = guest()
        declined.screenReader.cardDeclined = true
        #expect(declined.screenReader.lastReader == nil)
        var remembered = guest()
        remembered.screenReader.lastReader = reader
        #expect(!remembered.screenReader.cardDeclined)
    }

    @Test func aStoredValueOfAnotherKindIsNoChoiceAndNeverFailsTheLoad() throws {
        let bad = [
            #""screenReader":"yes""#,
            #""screenReader":{"cardDeclined":"yes","lastReader":7}"#,
            #""screenReader":{"cardDeclined":true,"lastReader":"not a component"}"#,
            #""screenReader":{"cardDeclined":true,"lastReader":"a/b/c"}"#,
            #""screenReader":{"cardDeclined":true,"lastReader":""}"#,
            #""screenReader":{"cardDeclined":true,"lastReader":null}"#,
        ]
        for value in bad {
            let stored = Data(
                "{\"cores\":4,\"memoryMiB\":3072,\"capacityGiB\":16,\"microphone\":false,\"includeInBackups\":false,\(value)}".utf8)
            let loaded = try JSONDecoder().decode(Guest.self, from: stored)
            #expect(loaded.screenReader.lastReader == nil, "\(value)")
            #expect(loaded.cores == 4 && loaded.capacityGiB == 16, "\(value)")
        }
        // A good decline beside a bad component is kept.
        let mixed = Data(
            #"{"cores":4,"memoryMiB":3072,"capacityGiB":16,"microphone":false,"includeInBackups":false,"screenReader":{"cardDeclined":true,"lastReader":"x"}}"#.utf8)
        #expect(try JSONDecoder().decode(Guest.self, from: mixed).screenReader.cardDeclined)
    }

    @Test func theRememberedReaderIsNeverTalkBack() {
        for service in ScreenReader.services {
            #expect(ScreenReaderChoices(lastReader: service).lastReader == nil)
        }
        #expect(ScreenReaderChoices(lastReader: reader).lastReader == reader)
        #expect(ScreenReaderChoices(lastReader: "$(x)/.Y").lastReader == nil)
    }

    @Test func erasingTheGuestsDataForgetsBoth() {
        var original = guest()
        original.screenReader = ScreenReaderChoices(cardDeclined: true, lastReader: reader)
        original.microphone = true
        let erased = original.erased
        #expect(erased.screenReader.isEmpty)
        #expect(erased.microphone)
    }
}
