#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that the iOS x86-64 engine check finds the engine however packaged,
and asks for it in the x86_64 runtime's executable alone."""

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


# What the x86_64 device runtime holds: the gadget engine's entry point and the
# x86-64 JIT (FEXCore's context factory and the first-party engine's
# constructor), which the FEXCore check asks for in the same executable.
RUNTIME = (
    GADGET
    + "namespace FEXCore { struct HostFeatures { int value; };\n"
    "namespace Context { struct Context {\n"
    "  static int CreateNewContext(const HostFeatures &features);\n"
    "}; } }\n"
    "int FEXCore::Context::Context::CreateNewContext("
    "const FEXCore::HostFeatures &features) { return features.value * 11; }\n"
    "namespace uml::cpu::x86_64::jit {\n"
    "struct FexEngine { explicit FexEngine(int capabilities); int value; };\n"
    "FexEngine::FexEngine(int capabilities) : value(capabilities * 3) {}\n"
    "}\n"
    "int kernarium_runtime(int value) {\n"
    "  FEXCore::HostFeatures features{value};\n"
    "  return FEXCore::Context::Context::CreateNewContext(features)\n"
    "      + uml::cpu::x86_64::jit::FexEngine(value).value;\n"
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


def xcframework(
    root: Path,
    name: str,
    slices: dict[str, Path],
    beside: dict[str, Path] | None = None,
) -> Path:
    """An XCFramework NAME whose slices hold the given binaries as the runtime
    executable NAME.framework/NAME, and BESIDE, binaries at other paths."""
    bundle = root / f"{name}.xcframework"
    for slice_name, binary in slices.items():
        framework = bundle / slice_name / f"{name}.framework"
        framework.mkdir(parents=True)
        shutil.copyfile(binary, framework / name)
    for relative, binary in (beside or {}).items():
        destination = bundle / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(binary, destination)
    bundle.mkdir(exist_ok=True)
    (bundle / "Info.plist").write_text("", encoding="utf-8")
    return bundle


def dsym(name: str) -> str:
    return f"dSYMs/{name}.framework.dSYM/Contents/Resources/DWARF/{name}"


def application(
    root: Path,
    name: str,
    executable: Path,
    frameworks: dict[str, Path],
) -> Path:
    """An application whose executable is the given binary and that embeds
    the given frameworks, each as FRAMEWORK.framework/FRAMEWORK."""
    bundle = root / f"{name}.app"
    bundle.mkdir()
    shutil.copyfile(executable, bundle / name)
    (bundle / "Info.plist").write_text("", encoding="utf-8")
    for framework, binary in frameworks.items():
        directory = bundle / "Frameworks" / f"{framework}.framework"
        directory.mkdir(parents=True)
        shutil.copyfile(binary, directory / framework)
    return bundle


def caller_failures(repository: Path) -> list[str]:
    """The packager asks for the engine in the x86_64 runtime executable alone
    (--x86-64-runtime) and holds every other framework to the absence."""
    packager = repository / "Kernarium/scripts/package-ios-frameworks.sh"
    text = packager.read_text(encoding="utf-8").replace("\\\n", " ")
    calls = [
        line.partition("check-no-x86-engine.py")[2].lstrip('"').strip()
        for line in text.splitlines()
        if "check-no-x86-engine.py" in line
        and not line.lstrip().startswith("#")
    ]
    if len(calls) != 2 or not calls[0].startswith("--x86-64-runtime ") or (
        calls[1].startswith("--")
    ):
        return [
            f"{packager.name}: expected the x86_64 runtime held to "
            f"--x86-64-runtime and every other framework to the default, "
            f"found {calls}"
        ]
    return []


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checker", type=Path, required=True)
    parser.add_argument(
        "--fexcore-checker", type=Path,
        help="the FEXCore check, which runs on the same runtime fixtures",
    )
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

        runtime_object = compile_object(root, "runtime", RUNTIME)
        empty_file = root / "empty.bin"
        empty_file.write_bytes(b"")
        name = "KRuntime_X86_64_fixture"
        runtimes = {
            "runtime": xcframework(root, name, {
                "ios-arm64": runtime_object,
                "ios-arm64-simulator": gadget,
            }),
            # A clean helper beside the runtime executable, which the
            # FEXCore check accepts: the engine is not asked of it.
            "helper": xcframework(root, "helper", {
                "ios-arm64": runtime_object,
                "ios-arm64-simulator": gadget,
            }, {
                "ios-arm64/Aux.framework/Aux": clean,
                "ios-arm64-simulator/Aux.framework/Aux": clean,
            }),
            "helper-engine": xcframework(root, "helper-engine", {
                "ios-arm64": runtime_object,
            }, {"ios-arm64/Aux.framework/Aux": gadget}),
            "dsym": xcframework(root, "dsym", {
                "ios-arm64": runtime_object,
            }, {f"ios-arm64/{dsym('dsym')}": gadget}),
            "dsym-clean": xcframework(root, "dsym-clean", {
                "ios-arm64": runtime_object,
            }, {f"ios-arm64/{dsym('dsym-clean')}": clean}),
            "clean-slice": xcframework(root, "clean-slice", {
                "ios-arm64": runtime_object, "ios-arm64-simulator": clean,
            }),
            "no-principal": xcframework(root, "no-principal", {
                "ios-arm64": runtime_object,
            }),
            "emptied": xcframework(root, "emptied", {
                "ios-arm64": runtime_object,
            }, {f"ios-arm64/{dsym('emptied')}": runtime_object}),
        }
        shutil.rmtree(
            runtimes["no-principal"] / "ios-arm64/no-principal.framework")
        (runtimes["no-principal"] / "ios-arm64/no-principal.framework"
         ).mkdir()
        shutil.copyfile(
            empty_file,
            runtimes["emptied"] / "ios-arm64/emptied.framework/emptied",
        )
        apps = {
            "app": application(root, "App", clean, {
                name: runtime_object, "MesaEGL": clean,
            }),
            "executable": application(root, "Executable", gadget, {
                name: runtime_object,
            }),
            "framework": application(root, "Framework", clean, {
                name: runtime_object, "MesaEGL": gadget,
            }),
            "clean-runtime": application(root, "CleanRuntime", clean, {
                name: clean,
            }),
            "none": application(root, "None", clean, {"MesaEGL": clean}),
            "two": application(root, "Two", clean, {
                name: runtime_object, name + "_other": runtime_object,
            }),
            "emptied": application(root, "Emptied", clean, {
                name: runtime_object,
            }),
        }
        shutil.copyfile(
            empty_file,
            apps["emptied"] / "Frameworks" / f"{name}.framework" / name,
        )

        absent = "carry no x86-64 engine"
        alone = "carry the x86-64 engine in the runtime alone"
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
            # The x86_64 runtime's XCFramework asks for the engine in the
            # runtime executable of each slice and its dSYM alone.
            ("runtime with the engine in both slices",
             ["--x86-64-runtime", runtimes["runtime"]], 0,
             "2 binaries " + alone),
            ("runtime with a clean helper",
             ["--x86-64-runtime", runtimes["helper"]], 0,
             "4 binaries " + alone),
            ("runtime with the engine in a helper",
             ["--x86-64-runtime", runtimes["helper-engine"]], 1,
             "Aux.framework/Aux: names 1 x86-64 engine symbol"),
            ("runtime with the engine in its dSYM",
             ["--x86-64-runtime", runtimes["dsym"]], 0, alone),
            ("runtime whose dSYM lacks the engine",
             ["--x86-64-runtime", runtimes["dsym-clean"]], 1,
             "DWARF/dsym-clean: defines no x86-64 gadget entry point"),
            ("runtime whose Simulator executable lacks the engine",
             ["--x86-64-runtime", runtimes["clean-slice"]], 1,
             "ios-arm64-simulator/clean-slice.framework/clean-slice: defines "
             "no x86-64 gadget entry point"),
            ("runtime whose slice holds no executable",
             ["--x86-64-runtime", runtimes["no-principal"]], 1,
             "holds no runtime executable no-principal.framework/no-principal"),
            ("runtime whose executable is empty beside its dSYM",
             ["--x86-64-runtime", runtimes["emptied"]], 1,
             "emptied.framework/emptied: is not a binary the check reads"),
            ("runtime that is not a directory",
             ["--x86-64-runtime", gadget], 1, "is not an XCFramework"),
            ("nm fails on the runtime",
             ["--nm", "false", "--x86-64-runtime", runtimes["runtime"]], 1,
             "nm failed"),
            # An application that embeds it: the one runtime executable.
            ("application with the engine in its runtime alone",
             ["--x86-64-application", apps["app"]], 0, "3 binaries " + alone),
            ("application whose own executable carries the engine",
             ["--x86-64-application", apps["executable"]], 1,
             "Executable: names 1 x86-64 engine symbol"),
            ("application whose other framework carries the engine",
             ["--x86-64-application", apps["framework"]], 1,
             "MesaEGL.framework/MesaEGL: names 1 x86-64 engine symbol"),
            ("application whose runtime lacks the engine",
             ["--x86-64-application", apps["clean-runtime"]], 1,
             "defines no x86-64 gadget entry point"),
            ("application without the runtime",
             ["--x86-64-application", apps["none"]], 1,
             "holds 0 frameworks named KRuntime_X86_64_*.framework"),
            ("application with two runtimes",
             ["--x86-64-application", apps["two"]], 1,
             "holds 2 frameworks named KRuntime_X86_64_*.framework"),
            ("application whose runtime executable is empty",
             ["--x86-64-application", apps["emptied"]], 1,
             "is not a binary the check reads"),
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

        # The packager runs both checks on the runtime, one after the other: a
        # runtime the engine check accepts is one the FEXCore check accepts
        # too, with a clean helper beside its executable.
        if options.fexcore_checker is not None:
            for label, case in (("runtime", "runtime"), ("helper", "helper")):
                both = [
                    run([
                        sys.executable, "-B", str(checker),
                        "--x86-64-runtime", str(runtimes[case]),
                    ])
                    for checker in (options.fexcore_checker, options.checker)
                ]
                for result in both:
                    if result.returncode != 0:
                        failures.append(
                            f"{label}: a packaging check refused it:\n"
                            f"{result.stdout}"
                        )
            applied = [
                run([
                    sys.executable, "-B", str(checker),
                    "--x86-64-application", str(apps["app"]),
                ])
                for checker in (options.fexcore_checker, options.checker)
            ]
            for result in applied:
                if result.returncode != 0:
                    failures.append(
                        f"application: an archive check refused it:\n"
                        f"{result.stdout}"
                    )

    failures.extend(caller_failures(options.checker.resolve().parent.parent))
    if failures:
        raise SystemExit("\n".join(failures))
    print("the iOS x86-64 engine check passed its cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
