// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation
import GuestHostCore
import Testing

@Test func projectLinksPointToTheRepositoryAndItsJitGuide() {
    #expect(ProjectLinks.repository.absoluteString == "https://github.com/imxieyi/Kernarium")
    #expect(ProjectLinks.jitGuide.absoluteString == "https://github.com/imxieyi/Kernarium/wiki/JIT")
}
