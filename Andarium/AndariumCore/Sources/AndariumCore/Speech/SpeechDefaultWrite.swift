// SPDX-License-Identifier: GPL-2.0-or-later

public enum SpeechDefaultWrite {
    public static let enabled = false
    public static let read = "settings get secure tts_default_synth"
    public static let write = "settings put secure tts_default_synth android.kernarium.speech"

    public static func shouldRead(
        offered: Bool, passed: Bool, alreadyWrote: Bool, enabled: Bool = Self.enabled
    ) -> Bool {
        enabled && offered && passed && !alreadyWrote
    }

    public static func settingIsUnset(_ shellOutput: String) -> Bool {
        shellOutput.split(whereSeparator: \.isWhitespace) == ["null"]
    }
}
