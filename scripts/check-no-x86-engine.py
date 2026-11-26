#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that a product carries the x86-64 gadget engine, or that it does not.

Only the iOS x86_64 runtime runs x86-64 userspace on iOS. Every other Mach-O
binary and static archive of an iOS product, among them the arm64 Linux and
Android runtimes, must name none of the engine's code: the gadget routines and
the C++ engine, Berkeley SoftFloat, which only the engine links, and FEX's
numeric library. The default is that absence: any symbol of the engine, defined or only
referenced, fails. --present asks for the engine instead, so a runtime built
from the wrong configuration fails its packaging: every binary must define the
gadget engine's entry point (uml_x86_64_gadget_enter) in executable code, which
SoftFloat, the C++ engine's names, a gadget's data table, another routine or a
reference that nothing defines cannot stand in for.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import re
import subprocess
import sys
from pathlib import Path


# Mach-O magics of both byte orders, thin and universal, and the ar magic.
MAGICS = (
    bytes.fromhex("feedfacf"),
    bytes.fromhex("cffaedfe"),
    bytes.fromhex("feedface"),
    bytes.fromhex("cefaedfe"),
    bytes.fromhex("cafebabe"),
    bytes.fromhex("bebafeca"),
    b"!<arch>\n",
)
NM_TIMEOUT_SECONDS = 300
# The engine's own names: the gadgets and their C interface (uml_x86_64_*),
# the C++ engine (uml::cpu::x86_64) and the numeric libraries it links. Only a
# symbol that starts a name counts, so the debug map's source paths, which
# name darwin/cpu/x86_64/, do not.
ENGINE = re.compile(
    r"^_(uml_x86_64_|_ZN3uml3cpu6x86_64|softfloat_|extF80_|f128_|"
    r"_ZN7FEXCore13cephes_128bit)"
)
# The gadget engine's entry points, which only the engine defines, and nm's
# type letters of a symbol defined in a text section (T external, t local).
GADGET = re.compile(r"^_uml_x86_64_gadget_enter(_16|_32|_64)?$")
IN_TEXT = "Tt"


def binaries(root: Path) -> list[Path]:
    candidates = [root] if root.is_file() else sorted(root.rglob("*"))
    found = []
    for path in candidates:
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as handle:
            head = handle.read(8)
        if any(head.startswith(magic) for magic in MAGICS):
            found.append(path)
    return found


def engine_symbols(
    path: Path, nm: list[str]
) -> tuple[list[str], list[str], str]:
    """The engine's symbols in PATH, the gadget entry points it defines in
    text, and nm's complaint when it failed."""
    listed = subprocess.run(
        [*nm, "-a", "-P", str(path)],
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        timeout=NM_TIMEOUT_SECONDS,
    )
    if listed.returncode != 0:
        return [], [], listed.stderr.strip() or "nm failed"
    rows = [line.split() for line in listed.stdout.splitlines() if line.split()]
    symbols = [row[0] for row in rows if ENGINE.match(row[0])]
    defined = [
        row[0]
        for row in rows
        if GADGET.match(row[0])
        and len(row) > 1
        and row[1] in IN_TEXT
    ]
    return symbols, defined, ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--nm",
        default="xcrun nm",
        help="nm command that lists Mach-O files and archives",
    )
    parser.add_argument(
        "--present",
        action="store_true",
        help="require the engine in every binary instead of its absence",
    )
    parser.add_argument("paths", nargs="+", type=Path)
    arguments = parser.parse_args()

    nm = arguments.nm.split()
    checked = 0
    failures = []
    for root in arguments.paths:
        if not root.exists():
            failures.append(f"{root}: does not exist")
            continue
        found = binaries(root)
        if not found:
            failures.append(f"{root}: holds no Mach-O binary or archive")
        for path in found:
            checked += 1
            symbols, defined, complaint = engine_symbols(path, nm)
            if complaint:
                failures.append(f"{path}: nm failed: {complaint}")
            elif symbols and not arguments.present:
                failures.append(
                    f"{path}: names {len(symbols)} x86-64 engine symbol(s), "
                    f"first {symbols[0]}"
                )
            elif arguments.present and not defined:
                failures.append(
                    f"{path}: defines no x86-64 gadget entry point "
                    f"({len(symbols)} engine symbol(s) named)"
                )
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    what = "carry the x86-64 engine" if arguments.present else (
        "carry no x86-64 engine")
    print(f"{checked} binaries {what}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
