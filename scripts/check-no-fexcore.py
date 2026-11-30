#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check which iOS binaries carry FEXCore.

The x86-64 JIT embeds FEXCore, and exactly one iOS binary carries it: the iOS
device build of the x86_64 Kernarium runtime. Every other Mach-O binary and
static archive of an iOS product, among them the arm64 Linux and Android
runtimes, the iOS Simulator's runtimes and UMLEmulator.xcframework, must name
no FEXCore symbol and hold none of FEXCore's own allocation names, which
survive symbol stripping. That absence is the default.

The x86-64 gadget engine links FEX's 128-bit numeric library, whose C++
namespace is FEXCore::cephes_128bit. --allow-numerics accepts the symbols of
that namespace, for the iOS Simulator's x86_64 runtime, and nothing else of
FEXCore.

--present asks for the JIT instead, for the iOS device x86_64 runtime: FEXCore
is accepted, and every binary must define FEXCore's context factory and the
first-party engine's constructor (FexEngine) in executable code, which the
numeric library, a bare reference, any other FEXCore symbol or libFEXCore alone
cannot stand in for, so a runtime built without the JIT fails its packaging.

The check fails closed. nm lists every architecture of a universal file, and
each must meet the scope. A symlink to a directory or to a binary, a thin
archive, an ELF object and a WebAssembly module are failures with their path,
not skipped files; LLVM bitcode and universal files with 64-bit offsets are
read like any other binary.

--x86-64-runtime takes the XCFramework of the x86_64 runtime and applies the
two rules to its slices, and only to the runtime executable the XCFramework's
name gives (NAME.framework/NAME) and its dSYM: ios-arm64, the device, is held
to --present and ios-arm64-simulator to --allow-numerics. Every other binary of
a slice, a nested framework or a helper among them, any other slice, and a
binary outside the slices are held to the default.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import re
import subprocess
import sys
from pathlib import Path


# What nm reads: Mach-O of both byte orders, thin and universal (32- and
# 64-bit file offsets), the ar magic and LLVM bitcode, raw and in Apple's
# wrapper.
MAGICS = (
    bytes.fromhex("feedfacf"),
    bytes.fromhex("cffaedfe"),
    bytes.fromhex("feedface"),
    bytes.fromhex("cefaedfe"),
    bytes.fromhex("cafebabe"),
    bytes.fromhex("bebafeca"),
    bytes.fromhex("cafebabf"),
    bytes.fromhex("bfbafeca"),
    b"!<arch>\n",
    bytes.fromhex("dec0170b"),
    b"BC\xc0\xde",
)
# Containers that hold code and that the check does not read: a thin archive
# keeps its members outside the file, so neither nm nor the allocation-name
# scan reaches them here. A package that holds one fails, with its path.
UNREAD = (
    (b"!<thin>\n", "a thin archive"),
    (b"\x7fELF", "an ELF object"),
    (b"\x00asm", "a WebAssembly module"),
)
# The names FEXCore gives its code and backend mappings.
MARKERS = (b"FEXMemJIT", b"FEXMem_CPUBackend")
NM_TIMEOUT_SECONDS = 300
# FEX's numeric library, the one FEXCore namespace the x86-64 gadget engine
# uses: ZN7FEXCore13cephes_128bit is FEXCore::cephes_128bit, after the one or
# two underscores a Mach-O symbol adds.
NUMERICS = re.compile(r"^_{1,2}ZN7FEXCore13cephes_128bit")
# The JIT's one entry into FEXCore, FEXCore::Context::Context::CreateNewContext,
# which only the engine calls, and nm's type letters of a symbol defined in a
# text section (T external, t local).
JIT_CONTEXT = re.compile(r"^_{1,2}ZN7FEXCore7Context7Context16CreateNewContext")
# The first-party half of the JIT: the engine class that the runtime's seam
# constructs, uml::cpu::x86_64::jit::FexEngine, whose constructor the packager's
# strip keeps. Linking libFEXCore alone defines the factory without it.
JIT_ENGINE = re.compile(r"^_{1,2}ZN3uml3cpu6x86_643jit9FexEngineC[12]E")
IN_TEXT = "Tt"
# nm's header of the symbols of one architecture of a universal file.
ARCHITECTURE = re.compile(r"\(for architecture ([^)]+)\):\s*$")
# The scopes a path is held to.
NONE = "none"
NUMERICS_ONLY = "numerics"
JIT = "jit"
# The slices of the x86_64 runtime's XCFramework.
DEVICE_SLICE = "ios-arm64"
SIMULATOR_SLICE = "ios-arm64-simulator"


def binaries(root: Path) -> tuple[list[Path], list[str]]:
    """The binaries under ROOT that nm reads, and a failure for each path the
    check cannot read or will not follow: a symlink to a directory or a
    binary, and a container it does not read."""
    if root.is_symlink():
        return [], [f"{root}: is a symlink; the check does not follow it"]
    candidates = [root] if root.is_file() else sorted(root.rglob("*"))
    found = []
    failures = []
    for path in candidates:
        if path.is_symlink():
            if hides_code(path):
                failures.append(
                    f"{path}: is a symlink; the check does not follow it"
                )
            continue
        if not path.is_file():
            continue
        what = container(path)
        if what is None:
            continue
        if what:
            failures.append(
                f"{path}: is {what}, which the check does not read"
            )
        else:
            found.append(path)
    return found, failures


def hides_code(link: Path) -> bool:
    """Whether the symlink LINK leads to a directory or to a file of code,
    which the check would then not look at."""
    target = link.resolve()
    return target.is_dir() or (
        target.is_file() and container(target) is not None
    )


def container(path: Path) -> str | None:
    """None when PATH holds no code the check looks for, an empty string
    when nm reads it, and what it is when the check does not read it."""
    with path.open("rb") as handle:
        head = handle.read(8)
    if any(head.startswith(magic) for magic in MAGICS):
        return ""
    for magic, what in UNREAD:
        if head.startswith(magic):
            return what
    return None


def listing(path: Path, nm: list[str]) -> tuple[dict[str, list[list[str]]], str]:
    """The symbols nm lists in PATH for each architecture of it, keyed by the
    architecture's name (empty for a file of one), and nm's complaint."""
    listed = subprocess.run(
        [*nm, "--arch=all", "-a", "-P", str(path)],
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        timeout=NM_TIMEOUT_SECONDS,
    )
    if listed.returncode != 0:
        return {}, f"nm failed: {listed.stderr.strip()}"
    groups: dict[str, list[list[str]]] = {"": []}
    arch = ""
    for line in listed.stdout.splitlines():
        header = ARCHITECTURE.search(line)
        if header:
            arch = header.group(1)
            groups.setdefault(arch, [])
            continue
        row = line.split()
        # A name and a type; the lines that only name a file or a member end
        # in a colon and have no type.
        if len(row) >= 2:
            groups[arch].append(row)
    if len(groups) > 1 and not groups[""]:
        del groups[""]
    return groups, ""


def problems(path: Path, nm: list[str], scope: str) -> list[str]:
    found = []
    data = path.read_bytes()
    if scope != JIT:
        for marker in MARKERS:
            if marker in data:
                found.append(f"{path}: holds FEXCore's {marker.decode()} name")
    groups, complaint = listing(path, nm)
    if complaint:
        found.append(f"{path}: {complaint}")
        return found
    if scope == JIT:
        for arch, rows in groups.items():
            where = f"{path} ({arch})" if arch else f"{path}"
            for pattern, missing in (
                (JIT_CONTEXT, "no FEXCore context factory, so it carries no "
                 "x86-64 JIT"),
                (JIT_ENGINE, "no x86-64 JIT engine (the FexEngine of the "
                 "runtime's seam), so libFEXCore alone is not the JIT"),
            ):
                if not any(
                    pattern.match(row[0]) and row[1] in IN_TEXT for row in rows
                ):
                    found.append(f"{where}: defines {missing}")
        return found
    symbols = [
        row[0]
        for rows in groups.values()
        for row in rows
        if "FEXCore" in row[0]
        and not (scope == NUMERICS_ONLY and NUMERICS.match(row[0]))
    ]
    if symbols:
        found.append(
            f"{path}: names {len(symbols)} FEXCore symbol(s), "
            f"first {symbols[0]}"
        )
    return found


def check(
    root: Path, scope: str, nm: list[str], scopes: dict[Path, str] | None = None
) -> tuple[int, list[str]]:
    """The binaries under ROOT held to SCOPE, except those SCOPES names, and
    what is wrong with them."""
    found, failures = binaries(root)
    if not found and not failures:
        return 0, [f"{root}: holds no Mach-O binary or archive"]
    for path in found:
        failures.extend(problems(path, nm, (scopes or {}).get(path, scope)))
    return len(found), failures


def runtime_files(entry: Path, name: str) -> tuple[Path, Path]:
    """The runtime executable of a slice named NAME, and its dSYM."""
    principal = entry / f"{name}.framework" / name
    dsym = (
        entry / "dSYMs" / f"{name}.framework.dSYM" / "Contents" / "Resources"
        / "DWARF" / name
    )
    return principal, dsym


def check_x86_64_runtime(root: Path, nm: list[str]) -> tuple[int, list[str]]:
    """The x86_64 runtime's XCFramework: the JIT in the device slice alone,
    and only in the runtime executable that the XCFramework's name gives and
    its dSYM. Every other binary of a slice is held to the default."""
    if not root.is_dir():
        return 0, [f"{root}: is not an XCFramework directory"]
    name = root.name.removesuffix(".xcframework")
    checked = 0
    failures = []
    slices = 0
    for entry in sorted(root.iterdir()):
        if entry.is_symlink():
            if hides_code(entry):
                failures.append(
                    f"{entry}: is a symlink; the check does not follow it"
                )
            continue
        if entry.is_dir():
            slices += 1
            if entry.name == DEVICE_SLICE:
                scope = JIT
            elif entry.name == SIMULATOR_SLICE:
                scope = NUMERICS_ONLY
            else:
                failures.append(
                    f"{entry}: the x86_64 runtime has a device and a "
                    "Simulator slice only"
                )
                scope = NONE
            principal, dsym = runtime_files(entry, name)
            if scope != NONE and not principal.is_file():
                failures.append(
                    f"{entry}: holds no runtime executable "
                    f"{name}.framework/{name}"
                )
            count, bad = check(
                entry, NONE, nm, {principal: scope, dsym: scope}
            )
        elif container(entry) is not None:
            count, bad = check(entry, NONE, nm)
        else:
            continue
        checked += count
        failures.extend(bad)
    if not slices:
        failures.append(f"{root}: holds no device or Simulator slice")
    return checked, failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--nm",
        default="xcrun nm",
        help="nm command that lists Mach-O files and archives",
    )
    scopes = parser.add_mutually_exclusive_group()
    scopes.add_argument(
        "--allow-numerics",
        action="store_true",
        help="accept the FEXCore::cephes_128bit symbols of the x86-64 "
        "gadget engine",
    )
    scopes.add_argument(
        "--present",
        action="store_true",
        help="require the x86-64 JIT in every binary instead of its absence",
    )
    scopes.add_argument(
        "--x86-64-runtime",
        action="store_true",
        help="hold each path, the x86_64 runtime's XCFramework, to the JIT "
        "in its device slice and to the numeric library in its Simulator "
        "slice",
    )
    parser.add_argument("paths", nargs="+", type=Path)
    arguments = parser.parse_args()

    nm = arguments.nm.split()
    scope = NONE
    if arguments.allow_numerics:
        scope = NUMERICS_ONLY
    elif arguments.present:
        scope = JIT
    total = 0
    failures = []
    for root in arguments.paths:
        if not root.exists():
            failures.append(f"{root}: does not exist")
            continue
        if arguments.x86_64_runtime:
            checked, bad = check_x86_64_runtime(root, nm)
        else:
            checked, bad = check(root, scope, nm)
        total += checked
        failures.extend(bad)
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    if arguments.present:
        print(f"the x86-64 JIT is in {total} binaries")
    elif arguments.x86_64_runtime:
        print(f"FEXCore is in the device slice alone of {total} binaries")
    else:
        print(f"no FEXCore in {total} binaries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
