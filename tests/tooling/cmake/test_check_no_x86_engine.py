#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that the iOS x86-64 engine check finds the engine however packaged."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


TIMEOUT_SECONDS = 120
CLEAN = (
    "int kernarium_fixture(int value) { return value + 1; }\n"
    # The runtime's x86 JIT tier accessors are not the engine, and a path
    # naming the engine's directory is no symbol.
    'const char *kernarium_path() { return "darwin/cpu/x86_64/"; }\n'
    "namespace uml::runtime { struct Context { int x86_jit_tier() const; }; "
    "int Context::x86_jit_tier() const { return 1; } }\n"
)
# The C++ engine namespace, a gadget routine and SoftFloat, each alone.
CPP_ENGINE = (
    "namespace uml::cpu::x86_64 { int decode(int value) { return value; } }\n"
    "int kernarium_fixture(int value) {\n"
    "  return uml::cpu::x86_64::decode(value);\n"
    "}\n"
)
GADGET = (
    'extern "C" int uml_x86_64_gadget_enter(int value) { return value; }\n'
    "int kernarium_fixture(int value) {\n"
    "  return uml_x86_64_gadget_enter(value);\n"
    "}\n"
)
SOFTFLOAT = (
    'extern "C" int softfloat_raiseFlags(int value) { return value; }\n'
    "int kernarium_fixture(int value) { return softfloat_raiseFlags(value); }\n"
)
# A reference to a gadget routine that nothing defines.
GADGET_REFERENCE = (
    'extern "C" int uml_x86_64_gadget_enter(int value);\n'
    "int kernarium_fixture(int value) {\n"
    "  return uml_x86_64_gadget_enter(value);\n"
    "}\n"
)
# A gadget's data table, which the engine's objects define as data, and a gadget
# routine that is not the entry point.
GADGET_DATA = (
    'extern "C" const int uml_x86_64_baked_zext_8_16_rr = 1;\n'
    "int kernarium_fixture(int value) {\n"
    "  return value + uml_x86_64_baked_zext_8_16_rr;\n"
    "}\n"
)
GADGET_OTHER = (
    'extern "C" int uml_x86_64_baked_add_16_rr(int value) { return value; }\n'
    "int kernarium_fixture(int value) {\n"
    "  return uml_x86_64_baked_add_16_rr(value);\n"
    "}\n"
)
NUMERICS = (
    "namespace FEXCore::cephes_128bit { int Kernel(int value) "
    "{ return value; } }\n"
    "int kernarium_fixture(int value) {\n"
    "  return FEXCore::cephes_128bit::Kernel(value);\n"
    "}\n"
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
    with tempfile.TemporaryDirectory(prefix="uml-no-x86-engine-") as directory:
        root = Path(directory)
        clean = compile_object(root, "clean", CLEAN)
        engine = compile_object(root, "engine", CPP_ENGINE)
        gadget = compile_object(root, "gadget", GADGET)
        softfloat = compile_object(root, "softfloat", SOFTFLOAT)
        numerics = compile_object(root, "numerics", NUMERICS)
        reference = compile_object(root, "reference", GADGET_REFERENCE)
        data = compile_object(root, "data", GADGET_DATA)
        other = compile_object(root, "other", GADGET_OTHER)
        archive = root / "libplanted.a"
        archived = run([
            "xcrun", "libtool", "-static", "-o", str(archive),
            str(clean), str(gadget),
        ])
        if archived.returncode != 0:
            raise SystemExit(f"could not archive the fixture:\n{archived.stdout}")
        # A framework binary nested in an application bundle.
        bundle = root / "Fixture.app" / "Frameworks" / "Fixture.framework"
        bundle.mkdir(parents=True)
        shutil.copyfile(engine, bundle / "Fixture")
        (root / "Fixture.app" / "Info.plist").write_text("", encoding="utf-8")
        empty = root / "Empty.app"
        empty.mkdir()
        (empty / "Info.plist").write_text("", encoding="utf-8")

        absent = "carry no x86-64 engine"
        cases = (
            ("clean object", [clean], 0, "1 binaries " + absent),
            ("C++ engine", [engine], 1, "x86-64 engine symbol"),
            ("gadget routine", [gadget], 1, "x86-64 engine symbol"),
            ("SoftFloat", [softfloat], 1, "x86-64 engine symbol"),
            ("numeric library", [numerics], 1, "x86-64 engine symbol"),
            ("archive member", [archive], 1, "x86-64 engine symbol"),
            ("nested framework", [root / "Fixture.app"], 1,
             "x86-64 engine symbol"),
            ("bundle without binaries", [empty], 1, "no Mach-O binary"),
            ("missing path", [root / "absent"], 1, "does not exist"),
            ("engine required, gadget defined", ["--present", gadget], 0,
             "carry the x86-64 engine"),
            ("engine required, archive with a gadget", ["--present", archive],
             0, "carry the x86-64 engine"),
            ("engine required, C++ engine only", ["--present", engine], 1,
             "defines no x86-64 gadget entry point"),
            ("engine required, SoftFloat only", ["--present", softfloat], 1,
             "defines no x86-64 gadget entry point"),
            ("engine required, numeric library only", ["--present", numerics],
             1, "defines no x86-64 gadget entry point"),
            ("engine required, a gadget's data table only",
             ["--present", data], 1,
             "defines no x86-64 gadget entry point"),
            ("engine required, another gadget routine only",
             ["--present", other], 1,
             "defines no x86-64 gadget entry point"),
            ("engine required, undefined gadget only",
             ["--present", reference], 1,
             "defines no x86-64 gadget entry point"),
            ("engine absent, undefined gadget reference", [reference], 1,
             "x86-64 engine symbol"),
            ("engine required, clean", ["--present", clean], 1,
             "defines no x86-64 gadget entry point"),
            ("engine required, one clean of two", ["--present", gadget, clean],
             1, "defines no x86-64 gadget entry point"),
            # A failed nm is a failure, not a clean binary.
            ("nm fails", ["--nm", "false", clean], 1, "nm failed"),
            ("nm fails, engine required", ["--nm", "false", "--present", gadget],
             1, "nm failed"),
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
    print("the iOS x86-64 engine check passed its cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
