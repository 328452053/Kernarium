#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that the dependency verifiers and the File API audit run as cmake -P.

A script run with cmake -P sets no policy version, so CMP0057 is unset: IN_LIST
is not an operator of if(), and an "Unknown arguments" error stops the script
at the first use, on every CMake before the one whose own default hides it.
The verifiers of dependencies/cmake and the architecture audit are such
scripts. Each must avoid that operator (list(FIND) does the same) or state its
own policy first with cmake_minimum_required or cmake_policy. This is a source
contract; a run under a CMake older than 3.27 proves the same, where a host
has one.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import re
import sys
from pathlib import Path


OPERATOR = re.compile(r"\bIN_LIST\b")
POLICY = re.compile(
    r"^\s*(cmake_minimum_required|cmake_policy)\s*\(", re.MULTILINE
)


def code_lines(path: Path) -> list[tuple[int, str]]:
    """The lines of PATH that are not comments, with their numbers."""
    return [
        (number, line)
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        )
        if not line.lstrip().startswith("#")
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    options = parser.parse_args()
    root = options.source_root

    scripts = sorted((root / "dependencies" / "cmake").glob("*.cmake"))
    scripts.append(root / "scripts" / "audit-cmake-file-api.cmake")
    failures = []
    for script in scripts:
        if not script.is_file():
            failures.append(f"{script}: does not exist")
            continue
        if POLICY.search(script.read_text(encoding="utf-8")):
            continue
        for number, line in code_lines(script):
            if OPERATOR.search(line):
                failures.append(
                    f"{script.relative_to(root)}:{number}: IN_LIST in a "
                    f"script that sets no policy: {line.strip()}"
                )
    # The contract finds what it is about.
    probe = root / "dependencies" / "cmake" / "VerifyIosX86Prefix.cmake"
    if not probe.is_file():
        failures.append(f"{probe}: does not exist")

    if failures:
        raise SystemExit("\n".join(failures))
    print(f"{len(scripts)} cmake -P scripts keep to the unset policy state")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
