#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Compare SwiftSyntax structure, token spellings and decoded string literals."""

from pathlib import Path
import runpy
import tempfile

COMMON = runpy.run_path(str(Path(__file__).with_name("verify-common.py")))
SWIFT = r"""
import Foundation
import SwiftParser
import SwiftSyntax

func signature(_ node: Syntax) -> [Data] {
    if let text = node.as(StringLiteralExprSyntax.self)?.representedLiteralValue {
        return [Data("string".utf8), Data(text.utf8)]
    }
    if let token = node.as(TokenSyntax.self) {
        return [Data(String(describing: token.tokenKind).utf8), Data(token.text.utf8)]
    }
    return [Data(String(describing: node.kind).utf8)]
        + node.children(viewMode: .sourceAccurate).flatMap(signature)
        + [Data()]
}

func parse(_ path: String) throws -> SourceFileSyntax {
    let source = try String(contentsOfFile: path, encoding: .utf8)
    let tree = Parser.parse(source: source)
    guard !tree.hasError else { fatalError("Swift parse error") }
    return tree
}

let before = try parse(CommandLine.arguments[1])
let after = try parse(CommandLine.arguments[2])
print(signature(Syntax(before)) == signature(Syntax(after)) ? "equal" : "different")
"""


def directive(data):
    line = data.partition(b"\n")[0]
    return line if line.startswith((b"// swift-tools-version:", b"#!")) else None


def verify(before, after, args):
    if directive(before) != directive(after):
        return False
    root = COMMON["SOURCE"]
    invoke = COMMON["invoke"]
    COMMON["FORMAT"]["verify_swift"](root)
    swiftc = Path(invoke(["/usr/bin/xcrun", "--find", "swiftc"], root).decode().strip())
    libraries = swiftc.parents[1] / "lib/swift/host"
    with tempfile.TemporaryDirectory(prefix="verify-swift-") as scratch:
        directory = Path(scratch)
        first, second = directory / "before.swift", directory / "after.swift"
        first.write_bytes(before)
        second.write_bytes(after)
        result = invoke(
            [
                "/usr/bin/xcrun",
                "swift",
                "-module-cache-path",
                directory / "cache",
                "-I",
                libraries,
                "-L",
                libraries,
                "-Xlinker",
                "-rpath",
                "-Xlinker",
                libraries,
                "-",
                first,
                second,
            ],
            root,
            SWIFT.encode(),
        )
    if result.strip() not in {b"equal", b"different"}:
        raise ValueError("unexpected SwiftSyntax verifier output")
    return result.strip() == b"equal"


if __name__ == "__main__":
    COMMON["main"](verify)
