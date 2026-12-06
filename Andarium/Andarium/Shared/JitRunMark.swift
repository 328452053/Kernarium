// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import SwiftUI

// What the running guest shows of its engine: a small "JIT" tag before the
// CPU sparkline in Settings' Stats rows, and a small bolt in the CPU title's
// row of the statistics capsule and of the cover strip. Both read
// `AppModel.runOnJit`, the engine this run's start decided, which the model
// keeps once per start; nil draws nothing and speaks nothing, as on a build
// or a host with no JIT. The words are in the `JIT` table, with the other
// JIT texts.

/// The words and the colour of the state.
enum JitRunMark {
    /// The colour of "on JIT", as Home's JIT status has it.
    static let onColor = Color.green

    static let spokenOn = String(
        localized: "on JIT", table: "JIT",
        comment: "VoiceOver, in Settings' CPU row and on the statistics capsule: this session runs on JIT. JIT is a name and stays as it is.")
    static let spokenOff = String(
        localized: "without JIT", table: "JIT",
        comment: "VoiceOver, in Settings' CPU row and on the statistics capsule: this session runs without JIT. JIT is a name and stays as it is.")

    /// What VoiceOver says of the state.
    static func spoken(_ jit: Bool) -> String { jit ? spokenOn : spokenOff }

    /// What VoiceOver reads for the capsule: the state, where there is one,
    /// then every figure (`Readout.spoken`).
    static func spoken(_ jit: Bool?, figures: String) -> String {
        guard let jit else { return figures }
        return ListWords.join([spoken(jit), figures])
    }
}

/// The capsule's and the cover strip's mark, after the CPU title: Home's bolt,
/// green on the JIT and grey and slashed without it. It takes its width in the
/// title's row and no height of its own, so that the title's row is as tall
/// as it is without it and the figures under every title keep their line. The
/// state is spoken with the figures, so the mark is hidden from VoiceOver.
struct JitBolt: View {
    let jit: Bool

    var body: some View {
        Image(systemName: jit ? "bolt.fill" : "bolt.slash.fill")
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(jit ? AnyShapeStyle(JitRunMark.onColor) : AnyShapeStyle(.secondary))
            .frame(height: 0)
            .accessibilityHidden(true)
    }
}

/// Settings' tag, before the CPU sparkline: "JIT" on green on the JIT, and
/// grey and struck through without it. It says its state in words to
/// VoiceOver, since colour and a strike are not words.
struct JitTag: View {
    let jit: Bool

    var body: some View {
        Text(verbatim: "JIT")
            .font(.system(size: 11, weight: .bold, design: .rounded))
            .strikethrough(!jit)
            .foregroundStyle(jit ? Color.white : Color.secondary)
            .padding(.horizontal, 5)
            .padding(.vertical, 1.5)
            .background {
                Capsule().fill(jit ? AnyShapeStyle(JitRunMark.onColor.gradient) : AnyShapeStyle(Color.secondary.opacity(0.18)))
            }
            .fixedSize()
            .accessibilityLabel(JitRunMark.spoken(jit))
    }
}
