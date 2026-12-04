// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

public enum ProjectLinks {
    public static let repository = URL(string: "https://github.com/imxieyi/Kernarium")!
    public static let jitGuide = repository.appending(path: "wiki/JIT")
}
