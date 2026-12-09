#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Compare typed shell ASTs, ignoring <<- leading tab indentation."""

import json
from pathlib import Path
import runpy

COMMON = runpy.run_path(str(Path(__file__).with_name("verify-common.py")))


def without_heredoc_tabs(parts):
    normalized = []
    at_line_start = True
    for part in parts:
        part = without_positions(part)
        if part.get("Type") == "Lit":
            chunks = []
            for index, segment in enumerate(part["Value"].split("\n")):
                if index > 0:
                    at_line_start = True
                if at_line_start:
                    segment = segment.lstrip("\t")
                chunks.append(segment)
                if segment:
                    at_line_start = False
            value = "\n".join(chunks)
            if not value:
                continue
            part = {**part, "Value": value}
        else:
            at_line_start = False
        normalized.append(part)
    return normalized


def without_positions(value):
    if isinstance(value, dict):
        result = {}
        dash_heredoc = value.get("Op") == "<<-"
        for key, member in value.items():
            if isinstance(member, dict) and set(member) == {"Offset", "Line", "Col"}:
                continue
            if key == "Hdoc" and dash_heredoc and isinstance(member, dict):
                parts = without_heredoc_tabs(member.get("Parts") or ())
                if not parts:
                    continue
                normalized_hdoc = without_positions(member)
                normalized_hdoc["Parts"] = parts
                result[key] = normalized_hdoc
                continue
            result[key] = without_positions(member)
        return result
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
