// SPDX-License-Identifier: GPL-2.0-or-later

import SwiftUI

/// What Home says after an icon of another profile's app was opened: which
/// profile has it, with the way to choose that one. It is kept in memory, so a
/// new launch has none.
struct ProfileIconCard: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let switcher = model.machines, let elsewhere = switcher.elsewhere {
            NoticeCard(
                symbol: "square.stack.3d.up.fill", color: .accentColor,
                title: ProfileWords.isElsewhere(app: elsewhere.app, profile: elsewhere.profile),
                text: ProfileWords.chooseThenReopen(elsewhere.profile),
                // Nothing is left to tap once that profile is the one chosen.
                action: switcher.chosenID == elsewhere.id ? nil : NoticeAction(
                    label: ProfileWords.choose(elsewhere.profile), identifier: "profile-icon-choose",
                    perform: {
                        switcher.choose(elsewhere.id)
                        withAnimation { switcher.elsewhere = nil }
                    }),
                onClose: { withAnimation { switcher.elsewhere = nil } })
        }
    }
}
