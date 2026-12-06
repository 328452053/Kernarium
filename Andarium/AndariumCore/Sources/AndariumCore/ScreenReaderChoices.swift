// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// What a guest remembers of Android's screen reader: that its person asked
/// the card that offers TalkBack never to come back, and which other screen
/// reader was last on, so that the switch in Settings can turn it on again.
/// Both belong to the guest's data and go with it (`Guest.erased`).
public struct ScreenReaderChoices: Equatable, Codable, Sendable {
    /// Don't Ask Again on the card: no card in this guest.
    public var cardDeclined = false
    /// The component of the other screen reader that was last on, a whole
    /// `package/class` (`ScreenReader.isComponent`).
    public var lastReader: String?

    public init(cardDeclined: Bool = false, lastReader: String? = nil) {
        self.cardDeclined = cardDeclined
        self.lastReader = Self.component(lastReader)
    }

    private enum CodingKeys: String, CodingKey {
        case cardDeclined, lastReader
    }

    /// A stored value of another kind is no choice: the record loads with the
    /// default for it, and a component that is not one is none.
    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        cardDeclined = (try? values.decodeIfPresent(Bool.self, forKey: .cardDeclined)) ?? false
        lastReader = Self.component((try? values.decodeIfPresent(String.self, forKey: .lastReader)) ?? nil)
    }

    private static func component(_ value: String?) -> String? {
        guard let value, ScreenReader.isComponent(Substring(value)),
              !ScreenReader.services.contains(value) else { return nil }
        return value
    }

    /// Nothing is remembered: the record a stored guest without one reads as.
    public var isEmpty: Bool { self == ScreenReaderChoices() }
}
