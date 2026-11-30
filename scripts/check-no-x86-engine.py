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

--x86-64-runtime takes the XCFramework of the x86_64 runtime and asks for the
engine in the runtime executable of each slice (NAME.framework/NAME, the
XCFramework's name) and in its dSYM alone: every other binary of it, a helper
or a nested framework, is held to the default absence. --x86-64-application
does the same for an application bundle that embeds the runtime, in its one
Frameworks/KRuntime_X86_64_*.framework executable, and holds the application's
own executable and every other framework to the absence.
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


# The framework an application embeds the x86_64 runtime as.
APPLICATION_RUNTIME = "KRuntime_X86_64_*.framework"


def dsym_of(entry: Path, name: str) -> Path:
    return (
        entry / "dSYMs" / f"{name}.framework.dSYM" / "Contents" / "Resources"
        / "DWARF" / name
    )


def runtime_principals(root: Path) -> tuple[set[Path], list[str]]:
    """The binaries of the XCFramework ROOT that must carry the engine: the
    runtime executable of each slice and its dSYM, and a failure for a slice
    that has no executable."""
    name = root.name.removesuffix(".xcframework")
    principals: set[Path] = set()
    failures = []
    if not root.is_dir():
        return principals, [f"{root}: is not an XCFramework directory"]
    for entry in sorted(root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        principal = entry / f"{name}.framework" / name
        if not principal.is_file():
            failures.append(
                f"{entry}: holds no runtime executable "
                f"{name}.framework/{name}"
            )
        principals.update((principal, dsym_of(entry, name)))
    return principals, failures


def application_principals(root: Path) -> tuple[set[Path], list[str]]:
    """The binary of the application ROOT that must carry the engine: the
    executable of its one x86_64 runtime framework."""
    frameworks = root / "Frameworks"
    runtimes = (
        sorted(frameworks.glob(APPLICATION_RUNTIME))
        if frameworks.is_dir() and not frameworks.is_symlink() else []
    )
    if len(runtimes) != 1 or runtimes[0].is_symlink():
        return set(), [
            f"{root}: holds {len(runtimes)} frameworks named "
            f"{APPLICATION_RUNTIME}, expected one"
        ]
    name = runtimes[0].name.removesuffix(".framework")
    principal = runtimes[0] / name
    if not principal.is_file():
        return set(), [
            f"{runtimes[0]}: holds no runtime executable {name}"
        ]
    return {principal}, []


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
    scopes = parser.add_mutually_exclusive_group()
    scopes.add_argument(
        "--present",
        action="store_true",
        help="require the engine in every binary instead of its absence",
    )
    scopes.add_argument(
        "--x86-64-runtime",
        action="store_true",
        help="require the engine in the runtime executable of each slice of "
        "each path, the x86_64 runtime's XCFramework, and in its dSYM, and "
        "its absence from every other binary of it",
    )
    scopes.add_argument(
        "--x86-64-application",
        action="store_true",
        help="require the engine in the x86_64 runtime executable that each "
        "path, an application, embeds, and its absence from every other "
        "binary of it",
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
        principals: set[Path] = set()
        if arguments.x86_64_runtime:
            principals, missing = runtime_principals(root)
            failures.extend(missing)
        elif arguments.x86_64_application:
            principals, missing = application_principals(root)
            failures.extend(missing)
        found = binaries(root)
        if not found:
            failures.append(f"{root}: holds no Mach-O binary or archive")
        for path in found:
            checked += 1
            required = arguments.present or path in principals
            symbols, defined, complaint = engine_symbols(path, nm)
            if complaint:
                failures.append(f"{path}: nm failed: {complaint}")
            elif symbols and not required:
                failures.append(
                    f"{path}: names {len(symbols)} x86-64 engine symbol(s), "
                    f"first {symbols[0]}"
                )
            elif required and not defined:
                failures.append(
                    f"{path}: defines no x86-64 gadget entry point "
                    f"({len(symbols)} engine symbol(s) named)"
                )
        # A runtime executable that the scan did not read (an empty file, a
        # link, contents it does not recognize) is not a clean one.
        failures.extend(
            f"{path}: is not a binary the check reads"
            for path in sorted(principals)
            if path.is_file() and path not in found
        )
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    if arguments.present:
        what = "carry the x86-64 engine"
    elif arguments.x86_64_runtime or arguments.x86_64_application:
        what = "carry the x86-64 engine in the runtime alone"
    else:
        what = "carry no x86-64 engine"
    print(f"{checked} binaries {what}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
