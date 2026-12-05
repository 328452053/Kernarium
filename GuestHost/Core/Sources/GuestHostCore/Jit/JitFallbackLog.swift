// SPDX-License-Identifier: GPL-2.0-or-later

extension JitAnswer {
    /// The line a start that required the JIT and ran without it logs, in
    /// English, for the benchmark tooling that reads it; nil for an answer
    /// that is no such fall-back.
    public func fallbackLog(application: String, engine: String) -> String? {
        switch self {
        case .ready: nil
        case .disabled: "Started without JIT: the launch keeps the \(engine) engine."
        case .noDebugger: "Started without JIT: StikDebug is not connected."
        case .failed: Self.preparationTimedOutLog
        case .otherSettings:
            "Started without JIT: the CPU or memory changed after StikDebug prepared it. Open \(application) from StikDebug again."
        case .unsupported: "Started without JIT: this copy of \(application) cannot use it."
        }
    }

    /// A start whose preparation reached its deadline uses the same line as a failure.
    public static let preparationTimedOutLog = "Started without JIT: StikDebug could not prepare it."
}
