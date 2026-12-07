// SPDX-License-Identifier: GPL-2.0-or-later

public struct SpeechVoice: Equatable, Sendable {
    public enum Quality: Int, Sendable {
        case standard, enhanced, premium
    }

    public let identifier: String
    public let tag: String
    public let quality: Quality
    public let eligible: Bool

    public init(identifier: String, tag: String, quality: Quality, personal: Bool = false, novelty: Bool = false) {
        self.identifier = identifier
        self.tag = tag
        self.quality = quality
        eligible = !personal && !novelty
    }
}

public struct SpeechVoices {
    private var inventory: [SpeechVoice] = []
    private var misses: [String: Int] = [:]

    public init() {}

    public mutating func update(_ voices: [SpeechVoice]) {
        inventory = voices.filter(\.eligible)
        let present = Set(inventory.map(\.identifier))
        misses = misses.filter { $0.value >= 3 || present.contains($0.key) }
    }

    public var tags: [String] {
        var seen: Set<String> = []
        let tags = eligible.compactMap { SpeechProtocol.reducedTag($0.tag) }.sorted()
        return Array(tags.filter { seen.insert($0.lowercased()).inserted }.prefix(SpeechProtocol.maximumVoiceTags))
    }

    public var eligible: [SpeechVoice] {
        inventory.filter { misses[$0.identifier, default: 0] < 3 }
    }

    public mutating func completedFirstOutput(_ voice: SpeechVoice) {
        if misses[voice.identifier, default: 0] < 3 { misses.removeValue(forKey: voice.identifier) }
    }

    /// Returns true when this miss first sets the voice aside.
    public mutating func missedFirstOutput(_ voice: SpeechVoice) -> Bool {
        guard voice.quality == .enhanced, misses[voice.identifier, default: 0] < 3 else { return false }
        misses[voice.identifier, default: 0] += 1
        return misses[voice.identifier] == 3
    }

    public func select(_ tag: String, silentCheck: Bool = false) -> SpeechVoice? {
        let tag = tag.lowercased()
        let language = Self.language(tag)
        let fallback: [String]
        switch language {
        case "en": fallback = ["en-us", "en-gb"]
        case "es": fallback = ["es-es", "es-mx"]
        case "pt": fallback = ["pt-pt", "pt-br"]
        case "fr": fallback = ["fr-fr", "fr-ca"]
        case "zh": fallback = tag == "zh-tw" ? ["zh-cn", "zh-tw"] : ["zh-tw", "zh-cn"]
        case "yue": fallback = ["zh-hk", "yue"]
        default: fallback = []
        }
        func rank(_ voice: SpeechVoice) -> (Int, Int, String) {
            let candidate = SpeechProtocol.reducedTag(voice.tag)?.lowercased() ?? ""
            let region = candidate == tag ? 0 : (fallback.firstIndex(of: candidate) ?? fallback.count) + 1
            return (region, -voice.quality.rawValue, voice.identifier)
        }
        return eligible.lazy.filter {
            guard let candidate = SpeechProtocol.reducedTag($0.tag)?.lowercased() else { return false }
            if silentCheck { return candidate == tag && $0.quality != .enhanced }
            return Self.language(candidate) == language
        }.min { rank($0) < rank($1) }
    }

    private static func language(_ tag: String) -> Substring {
        let subtags = tag.split(separator: "-")
        if subtags.first == "cmn" { return "zh" }
        if subtags.first == "zh", subtags.contains("hk") || subtags.contains("mo") {
            return "yue"
        }
        return subtags.first ?? ""
    }
}
