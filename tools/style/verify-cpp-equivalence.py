#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Compare raw Apple Clang token spellings and preprocessor boundaries."""

from pathlib import Path
import re
import runpy
import subprocess

COMMON = runpy.run_path(str(Path(__file__).with_name("verify-common.py")))
TOKEN = re.compile(
    rb"(\w+) '(.*?)'\t([^\n]*?(?:\[UnClean='.*?'\][^\n]*?)?)"
    rb"\tLoc=<<stdin>:[0-9]+:[0-9]+>\n", re.S,
)


def signature(data, language):
    root = COMMON["SOURCE"]
    result = subprocess.run(
        ["/usr/bin/xcrun", "clang", "-cc1", "-x", language, "-dump-raw-tokens", "-"],
        cwd=root, input=data, capture_output=True, timeout=25,
    )
    if result.returncode:
        raise ValueError(f"Clang raw lexer failed: {result.stderr.decode(errors='replace')}")
    offset = 0
    tokens = []
    directive = []
    spaced = False
    while offset < len(result.stderr):
        token = TOKEN.match(result.stderr, offset)
        if not token:
            raise ValueError("could not parse Clang raw tokens")
        offset = token.end()
        kind, spelling, flags = token.groups()
        if kind == b"comment" or (kind == b"unknown" and spelling.isspace()):
            spaced = True
            continue
        begins_line = b"[StartOfLine]" in flags
        if directive and begins_line:
            tokens.append(tuple(directive))
            directive = []
        if directive or (begins_line and kind == b"hash"):
            if (len(directive) == 3 and directive[1][1] == b"define"
                    and kind == b"l_paren" and spaced):
                directive.append((b"space", b" "))
            directive.append((kind, spelling))
        else:
            tokens.append((kind, spelling))
        spaced = False
    if directive:
        tokens.append(tuple(directive))
    return tokens


def stringifies(tokens):
    return any(
        len(directive) > 3 and directive[0][0] == b"hash"
        and directive[1] == (b"raw_identifier", b"define")
        and any(kind == b"hash" for kind, _ in directive[3:])
        for directive in tokens
        if directive and isinstance(directive[0], tuple)
    )


def verify(before, after, args):
    tokens = signature(before, args.language)
    if tokens != signature(after, args.language):
        return False
    if not stringifies(tokens):
        return True
    # Whitespace between tokens is observable after macro stringification.
    # Ask Clang to expand macros, then compare the resulting token spellings.
    command = ["/usr/bin/xcrun", "clang", "-E", "-P", "-x", args.language, "-"]
    root = COMMON["SOURCE"]
    expand = COMMON["invoke"]
    return signature(expand(command, root, before), args.language) == signature(
        expand(command, root, after), args.language)


def options(parser):
    parser.add_argument("--language", choices=("c", "c++", "objective-c", "objective-c++"),
                        default="c++")


if __name__ == "__main__":
    COMMON["main"](verify, options)
