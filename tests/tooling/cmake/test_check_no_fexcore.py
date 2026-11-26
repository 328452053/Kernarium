#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that the iOS FEXCore check finds FEXCore however it is packaged."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


TIMEOUT_SECONDS = 120
CLEAN = "int kernarium_fixture(int value) { return value + 1; }\n"
PLANTED = (
    "namespace FEXCore { int Embedded(int value) { return value * 3; } }\n"
    "int kernarium_fixture(int value) { return FEXCore::Embedded(value); }\n"
)
# The x86-64 gadget engine links FEX's numeric library, which lives in a
# namespace of FEXCore's name. It is not the JIT, and only it may be allowed.
NUMERICS = (
    "namespace FEXCore::cephes_128bit {\n"
    "int Kernel(int value) { return value * 2; }\n"
    "namespace { int Helper(int value) { return value + 7; } }\n"
    "int Apply(int value) { return Helper(Kernel(value)); }\n"
    "}\n"
    "int kernarium_fixture(int value) {\n"
    "  return FEXCore::cephes_128bit::Apply(value);\n"
    "}\n"
)
# A FEXCore namespace that only has the numeric library's name inside it, and
# one whose name only begins with it, are the JIT's, not the library's.
NESTED = (
    "namespace FEXCore::Backend::cephes_128bit {\n"
    "int Kernel(int value) { return value * 5; }\n"
    "}\n"
    "int kernarium_fixture(int value) {\n"
    "  return FEXCore::Backend::cephes_128bit::Kernel(value);\n"
    "}\n"
)
PREFIXED = (
    "namespace FEXCore::cephes_128bit_jit {\n"
    "int Kernel(int value) { return value * 7; }\n"
    "}\n"
    "int kernarium_fixture(int value) {\n"
    "  return FEXCore::cephes_128bit_jit::Kernel(value);\n"
    "}\n"
)
# FEXCore names its code mappings; the name outlives a stripped symbol table.
STRIPPED = (
    'extern "C" const char *kernarium_name() { return "FEXMemJIT"; }\n'
)


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=TIMEOUT_SECONDS,
    )


def compile_object(root: Path, name: str, source: str) -> Path:
    source_path = root / f"{name}.cpp"
    source_path.write_text(source, encoding="utf-8")
    output = root / f"{name}.o"
    built = run([
        "xcrun", "--sdk", "iphoneos", "clang++", "-std=c++20",
        "-target", "arm64-apple-ios26.0", "-c", str(source_path),
        "-o", str(output),
    ])
    if built.returncode != 0:
        raise SystemExit(f"could not compile {name}:\n{built.stdout}")
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checker", type=Path, required=True)
    options = parser.parse_args()

    failures = []
    with tempfile.TemporaryDirectory(prefix="uml-no-fexcore-") as directory:
        root = Path(directory)
        clean = compile_object(root, "clean", CLEAN)
        planted = compile_object(root, "planted", PLANTED)
        stripped = compile_object(root, "stripped", STRIPPED)
        numerics = compile_object(root, "numerics", NUMERICS)
        nested = compile_object(root, "nested", NESTED)
        prefixed = compile_object(root, "prefixed", PREFIXED)
        stripped_copy = root / "stripped-nosyms.o"
        shutil.copyfile(stripped, stripped_copy)
        strip = run(["xcrun", "strip", "-x", str(stripped_copy)])
        if strip.returncode != 0:
            raise SystemExit(f"could not strip the fixture:\n{strip.stdout}")
        archive = root / "libplanted.a"
        archived = run([
            "xcrun", "libtool", "-static", "-o", str(archive),
            str(clean), str(planted),
        ])
        if archived.returncode != 0:
            raise SystemExit(f"could not archive the fixture:\n{archived.stdout}")
        # A framework binary nested in an application bundle.
        bundle = root / "Fixture.app" / "Frameworks" / "Fixture.framework"
        bundle.mkdir(parents=True)
        shutil.copyfile(planted, bundle / "Fixture")
        (root / "Fixture.app" / "Info.plist").write_text("", encoding="utf-8")
        # The numeric library beside a real FEXCore member in one archive.
        mixed = root / "libmixed.a"
        mixed_built = run([
            "xcrun", "libtool", "-static", "-o", str(mixed),
            str(numerics), str(planted),
        ])
        if mixed_built.returncode != 0:
            raise SystemExit(f"could not archive the fixture:\n{mixed_built.stdout}")
        empty = root / "Empty.app"
        empty.mkdir()
        (empty / "Info.plist").write_text("", encoding="utf-8")

        cases = (
            ("clean object", [clean], 0, "no FEXCore in 1 binaries"),
            ("planted object", [planted], 1, "FEXCore symbol"),
            ("stripped name", [stripped_copy], 1, "FEXMemJIT"),
            ("planted archive member", [archive], 1, "FEXCore symbol"),
            ("nested framework", [root / "Fixture.app"], 1, "FEXCore symbol"),
            ("bundle without binaries", [empty], 1, "no Mach-O binary"),
            ("numeric library", [numerics], 1, "FEXCore symbol"),
            (
                "numeric library allowed",
                ["--allow-numerics", numerics], 0,
                "no FEXCore in 1 binaries",
            ),
            (
                "engine with the numeric library allowed",
                ["--allow-numerics", planted], 1, "FEXCore symbol",
            ),
            (
                "archive member with the numeric library allowed",
                ["--allow-numerics", mixed], 1, "FEXCore symbol",
            ),
            (
                "numeric library's name nested in another namespace",
                ["--allow-numerics", nested], 1, "FEXCore symbol",
            ),
            (
                "namespace that only begins with the library's name",
                ["--allow-numerics", prefixed], 1, "FEXCore symbol",
            ),
            # A failed nm is a failure, not a clean binary.
            ("nm fails", ["--nm", "false", clean], 1, "nm failed"),
            (
                "nm fails with the numeric library allowed",
                ["--nm", "false", "--allow-numerics", numerics], 1,
                "nm failed",
            ),
            (
                "stripped name with the numeric library allowed",
                ["--allow-numerics", stripped_copy], 1, "FEXMemJIT",
            ),
        )
        for label, paths, expected, message in cases:
            checked = run([
                sys.executable, "-B", str(options.checker),
                *map(str, paths),
            ])
            if checked.returncode != expected or message not in checked.stdout:
                failures.append(
                    f"{label}: status {checked.returncode}, expected "
                    f"{expected} with {message!r}:\n{checked.stdout}"
                )

    if failures:
        raise SystemExit("\n".join(failures))
    accepted = sum(1 for case in cases if case[2] == 0)
    print(
        f"the iOS FEXCore check accepted {accepted} and rejected "
        f"{len(cases) - accepted} of {len(cases)} cases"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
