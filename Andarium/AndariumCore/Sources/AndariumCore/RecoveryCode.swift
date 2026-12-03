// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation

/// The recovery code as a person writes it down and types it: its 15 bytes
/// (120 bits) as 24 Crockford base32 symbols and a check symbol, in five groups
/// of five. What the host stores and derives from is the 15 bytes
/// (`KeyStoreRecoveryFile`); this is only the text.
enum RecoveryCode {
    /// Crockford's 32 symbols: the digits and the letters but I, L, O and U.
    static let symbols = Array("0123456789ABCDEFGHJKMNPQRSTVWXYZ")
    /// The check symbol is the code's value modulo 37, written with the 32
    /// symbols and five more (Crockford's check symbols).
    static let checkSymbols = symbols + Array("*~$=U")
    static let separator: Character = "-"
    static let groupSize = 5
    static let dataSymbolCount = 24

    /// Why typed text is not a code. None says which symbol was wrong beyond
    /// the kind of fault: the screen asks for the whole code again.
    enum Fault: Error, Equatable, Sendable {
        /// Not 25 symbols once the separators are left out.
        case length
        /// A character that is no symbol of its place.
        case symbol
        /// 25 symbols whose check symbol is not the one the other 24 give.
        case check
    }

    private static let checkModulus = 37

    /// The check symbol of a code.
    static func checkSymbol(of code: Data) -> Character? {
        guard code.count == KeyStoreRecoveryFile.codeLength else { return nil }
        let value = code.reduce(0) { ($0 * 256 + Int($1)) % checkModulus }
        return checkSymbols[value]
    }

    /// The code as it is shown: 25 symbols in five groups of five.
    static func text(of code: Data) -> String? {
        guard let check = checkSymbol(of: code) else { return nil }
        var buffer = 0
        var bits = 0
        var symbolsOut: [Character] = []
        for byte in code {
            buffer = (buffer << 8) | Int(byte)
            bits += 8
            while bits >= 5 {
                bits -= 5
                symbolsOut.append(symbols[(buffer >> bits) & 31])
            }
            buffer &= (1 << bits) - 1
        }
        symbolsOut.append(check)
        return stride(from: 0, to: symbolsOut.count, by: groupSize)
            .map { String(symbolsOut[$0 ..< min($0 + groupSize, symbolsOut.count)]) }
            .joined(separator: String(separator))
    }

    /// The 15 bytes of typed text. Letters may be of either case; separators
    /// (hyphens, dashes, spaces) are left out wherever they are; O reads as 0,
    /// and I and L as 1.
    static func code(from text: String) throws -> Data {
        var typed: [Character] = []
        for scalar in text.unicodeScalars {
            if scalar == "-" || (0x2010 ... 0x2015).contains(scalar.value)
                || CharacterSet.whitespacesAndNewlines.contains(scalar) {
                continue
            }
            guard scalar.isASCII else { throw Fault.symbol }
            var character = Character(scalar)
            if let upper = character.uppercased().first, character.isLetter { character = upper }
            switch character {
            case "O": character = "0"
            case "I", "L": character = "1"
            default: break
            }
            typed.append(character)
        }
        guard typed.count == dataSymbolCount + 1 else { throw Fault.length }
        var buffer = 0
        var bits = 0
        var bytes = Data()
        for character in typed.prefix(dataSymbolCount) {
            guard let value = symbols.firstIndex(of: character) else { throw Fault.symbol }
            buffer = (buffer << 5) | value
            bits += 5
            if bits >= 8 {
                bits -= 8
                bytes.append(UInt8((buffer >> bits) & 0xff))
                buffer &= (1 << bits) - 1
            }
        }
        guard let last = typed.last, checkSymbols.contains(last) else { throw Fault.symbol }
        guard checkSymbol(of: bytes) == last else { throw Fault.check }
        return bytes
    }
}
