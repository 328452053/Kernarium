#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Compare typed shell ASTs, preserving words, comments and heredoc payloads."""

import json
from pathlib import Path
import runpy

COMMON = runpy.run_path(str(Path(__file__).with_name("verify-common.py")))


def without_positions(value):
    if isinstance(value, dict):
        return {
            key: without_positions(member)
            for key, member in value.items()
            if not (isinstance(member, dict) and set(member) == {"Offset", "Line", "Col"})
        }
    if isinstance(value, list):
        return [without_positions(member) for member in value]
    return value


def options(parser):
    parser.add_argument("--dialect", choices=("sh", "bash", "dash", "ksh"))
    parser.add_argument("--tools-prefix")


def verify(before, after, args):
    root = COMMON["SOURCE"]
    fmt = COMMON["FORMAT"]
    dialect = fmt["shell_of"](before, args.dialect)
    if dialect is None or fmt["shell_of"](after, args.dialect) != dialect:
        raise ValueError("a common shell dialect is required")
    first_line = lambda data: data.split(b"\n", 1)[0] if data.startswith(b"#!") else None
    if first_line(before) != first_line(after):
        return False
    tools = fmt["verify_tools"](root, args.tools_prefix)
    parser = {"sh": "posix", "dash": "posix", "ksh": "mksh"}.get(dialect, dialect)
    signatures = []
    for data in (before, after):
        if dialect in {"sh", "bash"}:
            COMMON["invoke"]([f"/bin/{dialect}", "-n"], root, data)
        ast = COMMON["invoke"]([tools / "shfmt", "-ln", parser, "--to-json"], root, data)
        signatures.append(without_positions(json.loads(ast)))
    return signatures[0] == signatures[1]


if __name__ == "__main__":
    COMMON["main"](verify, options)
