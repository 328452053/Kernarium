#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for lint-tools archive manifests and prefix verification."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import csv
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[3]
PREPARE_SCRIPT = REPO_ROOT / "dependencies/prepare.sh"
BUILD_SCRIPT = REPO_ROOT / "dependencies/build-lint-tools.sh"
VERIFY_CMAKE = REPO_ROOT / "dependencies/cmake/VerifyLintToolsPrefix.cmake"
LINT_MANIFEST = REPO_ROOT / "dependencies/lint-tools/archives.tsv"
LLVM_MANIFEST = REPO_ROOT / "dependencies/llvm/archives.tsv"

TOOLS = (
    ("clang-format", "CLANG_FORMAT"),
    ("ruff", "RUFF"),
    ("gersemi", "GERSEMI"),
    ("shfmt", "SHFMT"),
    ("shellcheck", "SHELLCHECK"),
    ("swiftlint", "SWIFTLINT"),
    ("rumdl", "RUMDL"),
)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_manifest_rows(path: Path) -> list[tuple[str, str, str]]:
    with path.open(encoding="utf-8") as stream:
        rows = list(
            csv.reader(
                (line for line in stream if line.strip() and not line.startswith("#")),
                delimiter="\t",
            )
        )
    assert rows and rows[0] == ["name", "url", "sha256"]
    return [(row[0], row[1], row[2]) for row in rows[1:]]


def pinned_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for name, _, _ in parse_manifest_rows(LLVM_MANIFEST):
        if name.startswith("llvm-project-") and name.endswith(".src.tar.xz"):
            versions["clang-format"] = name.removeprefix("llvm-project-").removesuffix(
                ".src.tar.xz"
            )
    for name, _, _ in parse_manifest_rows(LINT_MANIFEST):
        if name.startswith("ruff-") and name.endswith("-aarch64-apple-darwin.tar.gz"):
            versions["ruff"] = name.removeprefix("ruff-").removesuffix(
                "-aarch64-apple-darwin.tar.gz"
            )
        elif name.startswith("gersemi-") and name.endswith("-macos-arm"):
            versions["gersemi"] = name.removeprefix("gersemi-").removesuffix("-macos-arm")
        elif name.startswith("shfmt-") and name.endswith("-darwin-arm64"):
            versions["shfmt"] = name.removeprefix("shfmt-").removesuffix("-darwin-arm64")
        elif name.startswith("shellcheck-v") and name.endswith(".darwin.aarch64.tar.xz"):
            versions["shellcheck"] = name.removeprefix("shellcheck-v").removesuffix(
                ".darwin.aarch64.tar.xz"
            )
        elif name.startswith("swiftlint-") and name.endswith("-macos.zip"):
            versions["swiftlint"] = name.removeprefix("swiftlint-").removesuffix(
                "-macos.zip"
            )
        elif name.startswith("rumdl-v") and name.endswith("-aarch64-apple-darwin.tar.gz"):
            versions["rumdl"] = name.removeprefix("rumdl-v").removesuffix(
                "-aarch64-apple-darwin.tar.gz"
            )
    if set(versions) != {tool for tool, _ in TOOLS}:
        raise AssertionError(f"Unexpected pinned tool versions: {versions}")
    return versions


def run_command(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        timeout=30,
        check=False,
    )


class ManifestTests(unittest.TestCase):
    def test_tracked_manifests_validate(self) -> None:
        for manifest in (LINT_MANIFEST, LLVM_MANIFEST):
            result = run_command(
                [
                    str(PREPARE_SCRIPT),
                    "--validate-manifest-only",
                    "--archive-manifest",
                    str(manifest),
                ]
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_manifest_fixtures_fail(self) -> None:
        valid_rows = parse_manifest_rows(LINT_MANIFEST)
        valid_name, valid_url, valid_sha = valid_rows[0]
        cases = (
            ("bad-header", f"wrong\turl\tsha256\n{valid_name}\t{valid_url}\t{valid_sha}\n"),
            ("short-row", f"name\turl\tsha256\n{valid_name}\t{valid_url}\n"),
            (
                "http-url",
                f"name\turl\tsha256\n{valid_name}\thttp://example.invalid/{valid_name}\t{valid_sha}\n",
            ),
            (
                "url-credentials",
                f"name\turl\tsha256\n{valid_name}\thttps://user:pw@example.invalid/{valid_name}\t{valid_sha}\n",
            ),
            (
                "bad-sha256",
                f"name\turl\tsha256\n{valid_name}\t{valid_url}\tnot-a-sha256\n",
            ),
            (
                "duplicate-name",
                "name\turl\tsha256\n"
                f"{valid_name}\t{valid_url}\t{valid_sha}\n"
                f"{valid_name}\t{valid_url}\t{valid_sha}\n",
            ),
            (
                "unsafe-name",
                f"name\turl\tsha256\n../{valid_name}\t{valid_url}\t{valid_sha}\n",
            ),
        )
        with tempfile.TemporaryDirectory(prefix="uml-lint-manifest.") as tmp:
            tmp_dir = Path(tmp)
            for label, content in cases:
                manifest = tmp_dir / f"{label}.tsv"
                manifest.write_text(content, encoding="utf-8")
                result = run_command(
                    [
                        str(PREPARE_SCRIPT),
                        "--validate-manifest-only",
                        "--archive-manifest",
                        str(manifest),
                    ]
                )
                self.assertNotEqual(
                    result.returncode, 0, f"{label} unexpectedly passed validation"
                )

    def test_verify_empty_cache_fails_offline(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-empty-cache.") as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            result = run_command(
                [
                    str(PREPARE_SCRIPT),
                    "--verify",
                    "--cache",
                    str(cache_root),
                    "--archive-manifest",
                    str(LINT_MANIFEST),
                ]
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((cache_root / "archives").exists())

            (cache_root / "archives").mkdir()
            result2 = run_command(
                [
                    str(PREPARE_SCRIPT),
                    "--verify",
                    "--cache",
                    str(cache_root),
                    "--archive-manifest",
                    str(LINT_MANIFEST),
                ]
            )
            self.assertNotEqual(result2.returncode, 0)


class PrefixVerifierTests(unittest.TestCase):
    cmake_bin: str = "cmake"
    _temp_holder: tempfile.TemporaryDirectory[str] | None = None
    _arm64_stub: Path
    _x86_stub: Path
    _versions: dict[str, str]

    @classmethod
    def setUpClass(cls) -> None:
        cls._temp_holder = tempfile.TemporaryDirectory(prefix="uml-lint-stub.")
        work = Path(cls._temp_holder.name).resolve()
        cls._versions = pinned_versions()
        stub_c = work / "stub.c"
        stub_c.write_text(
            f"""#include <stdio.h>
#include <string.h>

int main(int argc, char **argv) {{
    const char *prog = (argc > 0 && argv[0]) ? argv[0] : "";
    const char *slash = strrchr(prog, '/');
    if (slash) prog = slash + 1;
    if (argc < 2) return 2;
    if (strcmp(prog, "swiftlint") == 0) {{
        if (strcmp(argv[1], "version") != 0) return 1;
        puts("{cls._versions['swiftlint']}");
        return 0;
    }}
    if (strcmp(argv[1], "--version") != 0) return 1;
    if (strcmp(prog, "clang-format") == 0) {{
        puts("clang-format version {cls._versions['clang-format']}");
    }} else if (strcmp(prog, "ruff") == 0) {{
        puts("ruff {cls._versions['ruff']}");
    }} else if (strcmp(prog, "gersemi") == 0) {{
        puts("gersemi {cls._versions['gersemi']}");
    }} else if (strcmp(prog, "shfmt") == 0) {{
        puts("{cls._versions['shfmt']}");
    }} else if (strcmp(prog, "shellcheck") == 0) {{
        puts("ShellCheck - shell script analysis tool");
        puts("version: {cls._versions['shellcheck']}");
    }} else if (strcmp(prog, "rumdl") == 0) {{
        puts("rumdl {cls._versions['rumdl']}");
    }} else {{
        return 1;
    }}
    return 0;
}}
""",
            encoding="utf-8",
        )
        cls._arm64_stub = work / "stub-arm64"
        cls._x86_stub = work / "stub-x86_64"
        for arch, out in (("arm64", cls._arm64_stub), ("x86_64", cls._x86_stub)):
            res = run_command(
                [
                    "xcrun",
                    "--sdk",
                    "macosx",
                    "clang",
                    "-arch",
                    arch,
                    str(stub_c),
                    "-o",
                    str(out),
                ]
            )
            if res.returncode != 0:
                raise RuntimeError(f"failed to build {arch} stub: {res.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._temp_holder is not None:
            cls._temp_holder.cleanup()

    def build_valid_prefix(self, root: Path) -> Path:
        prefix = root / "prefix"
        bin_dir = prefix / "bin"
        bin_dir.mkdir(parents=True)
        version_lines = {
            "clang-format": f"clang-format version {self._versions['clang-format']}",
            "ruff": f"ruff {self._versions['ruff']}",
            "gersemi": f"gersemi {self._versions['gersemi']}",
            "shfmt": self._versions["shfmt"],
            "shellcheck": f"version: {self._versions['shellcheck']}",
            "swiftlint": self._versions["swiftlint"],
            "rumdl": f"rumdl {self._versions['rumdl']}",
        }
        lines = [
            "LINT_TOOLS_RECEIPT_SCHEMA=1",
            f"LINT_TOOLS_MANIFEST_SHA256={sha256_file(LINT_MANIFEST)}",
            f"LLVM_MANIFEST_SHA256={sha256_file(LLVM_MANIFEST)}",
        ]
        for tool, key in TOOLS:
            dst = bin_dir / tool
            shutil.copyfile(self._arm64_stub, dst)
            dst.chmod(0o755)
            lines.append(f"TOOL_{key}_SHA256={sha256_file(dst)}")
            lines.append(f"TOOL_{key}_VERSION='{version_lines[tool]}'")
        (prefix / "receipt.env").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return prefix

    def verify_cmake(
        self,
        prefix: Path,
        manifest: Path = LINT_MANIFEST,
        llvm_manifest: Path = LLVM_MANIFEST,
    ) -> subprocess.CompletedProcess[str]:
        return run_command(
            [
                self.cmake_bin,
                f"-DPREFIX={prefix}",
                f"-DMANIFEST={manifest}",
                f"-DLLVM_MANIFEST={llvm_manifest}",
                "-P",
                str(VERIFY_CMAKE),
            ]
        )

    def verify_shell(self, prefix: Path) -> subprocess.CompletedProcess[str]:
        return run_command([str(BUILD_SCRIPT), "--verify-only", "--prefix", str(prefix)])

    def assert_both_pass(self, prefix: Path) -> None:
        cmake_res = self.verify_cmake(prefix)
        self.assertEqual(cmake_res.returncode, 0, cmake_res.stderr)
        shell_res = self.verify_shell(prefix)
        self.assertEqual(shell_res.returncode, 0, shell_res.stderr)

    def assert_both_fail(self, prefix: Path, label: str) -> None:
        cmake_res = self.verify_cmake(prefix)
        self.assertNotEqual(
            cmake_res.returncode, 0, f"VerifyLintToolsPrefix.cmake accepted {label}"
        )
        self.assertIn("dependencies/prepare.sh --archive-manifest", cmake_res.stderr)
        shell_res = self.verify_shell(prefix)
        self.assertNotEqual(
            shell_res.returncode, 0, f"build-lint-tools.sh --verify-only accepted {label}"
        )

    def test_valid_prefix_passes_both(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-valid.") as tmp:
            prefix = self.build_valid_prefix(Path(tmp).resolve())
            self.assert_both_pass(prefix)

    def test_missing_binary_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-missing.") as tmp:
            prefix = self.build_valid_prefix(Path(tmp).resolve())
            (prefix / "bin/ruff").unlink()
            self.assert_both_fail(prefix, "missing binary")

    def test_tampered_binary_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-tamper.") as tmp:
            prefix = self.build_valid_prefix(Path(tmp).resolve())
            target = prefix / "bin/shfmt"
            target.write_bytes(target.read_bytes() + b"\x00")
            self.assert_both_fail(prefix, "tampered binary")

    def test_stale_manifest_sha256_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-stale.") as tmp:
            root = Path(tmp).resolve()
            prefix = self.build_valid_prefix(root)
            receipt = prefix / "receipt.env"
            original = receipt.read_text(encoding="utf-8")

            receipt.write_text(
                original.replace(
                    f"LINT_TOOLS_MANIFEST_SHA256={sha256_file(LINT_MANIFEST)}",
                    f"LINT_TOOLS_MANIFEST_SHA256={'0' * 64}",
                ),
                encoding="utf-8",
            )
            self.assert_both_fail(prefix, "stale lint-tools manifest sha256")

            receipt.write_text(
                original.replace(
                    f"LLVM_MANIFEST_SHA256={sha256_file(LLVM_MANIFEST)}",
                    f"LLVM_MANIFEST_SHA256={'0' * 64}",
                ),
                encoding="utf-8",
            )
            self.assert_both_fail(prefix, "stale llvm manifest sha256")

            receipt.write_text(original, encoding="utf-8")
            edited_manifest = root / "edited-archives.tsv"
            edited_manifest.write_text(
                LINT_MANIFEST.read_text(encoding="utf-8") + "# edited\n",
                encoding="utf-8",
            )
            cmake_res = self.verify_cmake(prefix, manifest=edited_manifest)
            self.assertNotEqual(cmake_res.returncode, 0)

    def test_symlinked_receipt_and_binaries_fail(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-symlink.") as tmp:
            root = Path(tmp).resolve()
            prefix = self.build_valid_prefix(root)

            receipt = prefix / "receipt.env"
            real_receipt = root / "receipt.real"
            receipt.rename(real_receipt)
            receipt.symlink_to(real_receipt)
            self.assert_both_fail(prefix, "symlinked receipt.env")
            receipt.unlink()
            real_receipt.rename(receipt)

            gersemi = prefix / "bin/gersemi"
            gersemi.unlink()
            gersemi.symlink_to(prefix / "bin/shfmt")
            self.assert_both_fail(prefix, "symlinked binary")

            prefix2 = self.build_valid_prefix(root / "sub")
            prefix_link = root / "prefix-link"
            prefix_link.symlink_to(prefix2)
            self.assert_both_fail(prefix_link, "symlinked prefix")

    def test_wrong_architecture_binary_fails_shell_verifier(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-arch.") as tmp:
            root = Path(tmp).resolve()
            prefix = self.build_valid_prefix(root)
            rumdl = prefix / "bin/rumdl"
            shutil.copyfile(self._x86_stub, rumdl)
            rumdl.chmod(0o755)
            receipt = prefix / "receipt.env"
            lines = []
            for line in receipt.read_text(encoding="utf-8").splitlines():
                if line.startswith("TOOL_RUMDL_SHA256="):
                    lines.append(f"TOOL_RUMDL_SHA256={sha256_file(rumdl)}")
                else:
                    lines.append(line)
            receipt.write_text("\n".join(lines) + "\n", encoding="utf-8")
            shell_res = self.verify_shell(prefix)
            self.assertNotEqual(shell_res.returncode, 0)

    def test_absent_prefix_verify_does_not_create_parent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-absent.") as tmp:
            absent = Path(tmp).resolve() / "missing-parent/prefix"
            shell_res = self.verify_shell(absent)
            self.assertNotEqual(shell_res.returncode, 0)
            self.assertFalse(absent.parent.exists())

    def test_existing_prefix_build_refused(self) -> None:
        with tempfile.TemporaryDirectory(prefix="uml-lint-existing.") as tmp:
            prefix = self.build_valid_prefix(Path(tmp).resolve())
            res = run_command([str(BUILD_SCRIPT), "--prefix", str(prefix)])
            self.assertNotEqual(res.returncode, 0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode", choices=("manifest", "verifier", "all"), default="all"
    )
    parser.add_argument("--cmake", default="cmake")
    options, remaining = parser.parse_known_args()

    PrefixVerifierTests.cmake_bin = options.cmake
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    if options.mode in ("manifest", "all"):
        suite.addTests(loader.loadTestsFromTestCase(ManifestTests))
    if options.mode in ("verifier", "all"):
        suite.addTests(loader.loadTestsFromTestCase(PrefixVerifierTests))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
