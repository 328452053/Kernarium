#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Print digest-checked disassembly and imports for offline selector review."""

import argparse
import hashlib
from pathlib import Path
import re
import subprocess


def address_range(value):
    try:
        first, last = (int(part, 16) for part in value.split(":"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected hex START:STOP") from error
    if not 0 <= first < last <= 1 << 64 or last - first > 65536:
        raise argparse.ArgumentTypeError("expected a nonempty range of at most 64 KiB")
    return first, last


def objdump(tool, elf, *arguments):
    return subprocess.run(
        [tool, *arguments, str(elf.resolve())],
        check=True, capture_output=True, text=True, timeout=30,
    ).stdout


def inspect(arguments):
    with arguments.elf.open("rb") as source:
        header = source.read(64)
        if header[:7] != b"\x7fELF\x02\x01\x01" or header[18:20] != b"\x3e\x00":
            raise ValueError("expected a little-endian x86-64 ELF")
        digest = hashlib.sha256(header)
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != arguments.sha256:
        raise ValueError("ELF digest mismatch")
    print(f"{arguments.elf.name} sha256 {digest.hexdigest()}")

    if arguments.imports:
        symbols = objdump(arguments.objdump, arguments.elf, "--dynamic-syms")
        for name in arguments.imports:
            matches = [
                row for row in symbols.splitlines()
                if "*UND*" in row.split() and row.split()[-1] == name
            ]
            if not matches:
                raise ValueError(f"no undefined dynamic symbol {name}")
            for row in matches:
                print(row)

    for start, stop in arguments.range:
        output = objdump(
            arguments.objdump, arguments.elf,
            "--disassemble", "--x86-asm-syntax=intel",
            f"--start-address={start:#x}", f"--stop-address={stop:#x}",
        )
        instructions = [
            line.strip() for line in output.splitlines()
            if re.match(r"^\s*[0-9a-fA-F]+:\s", line)
        ]
        if not instructions:
            raise ValueError(f"no instructions in {start:#x}:{stop:#x}")
        print(f"[{start:#x}, {stop:#x})")
        print("\n".join(instructions))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("--sha256", required=True, help="expected ELF SHA-256")
    parser.add_argument("--objdump", default="llvm-objdump")
    parser.add_argument("--range", action="append", type=address_range, default=[])
    parser.add_argument("--import", action="append", dest="imports", default=[])
    arguments = parser.parse_args()
    if not arguments.range and not arguments.imports:
        parser.error("request at least one disassembly range or import")
    try:
        inspect(arguments)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"dispatch inspection: {error}\n")


if __name__ == "__main__":
    main()
