// SPDX-License-Identifier: GPL-2.0-or-later
import Foundation

/// Where the host's graphics side kept the guest waiting during a session, as
/// the runtime wrote it into the session record's graphics slot
/// (darwin/runtime/session_record.hpp).
///
/// The runtime words the slot for a person, so this reader keeps its text and
/// reads only the two counts of its opening lines. The record holds numbers,
/// the runtime's fixed words and the names of libraries and of their functions;
/// no path and no name of the guest's.
public struct GraphicsWaitRecord: Equatable, Sendable {
    /// The slot without its padding, ending in one newline.
    public var text: String
    /// How many times the guest had waited 3 s or longer.
    public var stalls: Int
    /// How many calls of the graphics service took 1 s or longer.
    public var slowCalls: Int

    private static let opening = "graphics waits of this session, "

    /// The most of a slot that is kept, the runtime's own size of it.
    public static let maximumBytes = 16 << 10

    /// Reads the graphics slot out of a session record's text (or the slot
    /// alone); nil when the text has none, as the records of the earlier
    /// layouts.
    public init?(text record: String) {
        // The kernel's quoted output is not the record's own lines.
        let own = record.components(separatedBy: "\nkernel-output\n")[0]
        var lines: [Substring] = []
        for line in own.split(separator: "\n", omittingEmptySubsequences: false) {
            if lines.isEmpty {
                // The slot before it ends in a newline, so it starts a line.
                if line.hasPrefix(Self.opening) { lines.append(line) }
            } else if line.hasPrefix("state ") {
                // The session's state follows the slot.
                break
            } else {
                lines.append(line)
            }
        }
        // The slot is padded with spaces to its size.
        while let last = lines.last, last.allSatisfy({ $0 == " " }) { lines.removeLast() }
        guard lines.count >= 3 else { return nil }
        let counts = lines[2]
        guard let stalls = Self.count(after: "stalls: ", in: counts),
            let slowCalls = Self.count(after: "service calls of 1 s or longer: ", in: counts)
        else { return nil }
        self.stalls = stalls
        self.slowCalls = slowCalls
        var kept = lines.joined(separator: "\n") + "\n"
        while kept.utf8.count > Self.maximumBytes { kept.removeLast() }
        text = kept
    }

    private static func count(after label: String, in line: Substring) -> Int? {
        guard let found = line.range(of: label) else { return nil }
        return Int(line[found.upperBound...].prefix { $0.isASCII && $0.isNumber })
    }
}
