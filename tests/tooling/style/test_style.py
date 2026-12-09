#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Exercise style policy against temporary repositories and pinned tools."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
FORMATTER = ROOT / "scripts/check-formatting.py"
LINTER = ROOT / "scripts/check-lint.py"
FORMAT = runpy.run_path(str(FORMATTER))
LINT = runpy.run_path(str(LINTER))
MANIFEST = "tools/style/excludes.tsv"
DIALECTS = "tools/style/shell-dialects.tsv"
MOPS = "tools/arm64-tests/mops-resume-corpus.py"
FIXTURES = {
    "cpp": ("native/fresh.cpp", "int f(){return 1;}\n"),
    "swift": ("apple/fresh.swift", "func f()->Int{return 1}\n"),
    "python": ("python/new/fresh.py", "value=1\n"),
    "cmake": ("build/nested/CMakeLists.txt", "set(  value  1 )\n"),
    "shell": ("scripts/fresh.sh", "#!/bin/sh\nif true;then\n  echo hi\nfi\n"),
}


class RepoCase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=BUILD, prefix="style-fixture-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "--template=", "-b", "main")
        self.put(MANIFEST, f"corpus\t{MOPS}\tpinned fixture\n"
                 "overlay\tgenerated/\theld tree\n")
        self.put(DIALECTS, "# path\tdialect\n")
        configs = set(FORMAT["CONFIG"].values()) | set(LINT["CONFIG"].values())
        for path in configs:
            shutil.copyfile(ROOT / path, self.repo / path)
        self.commit("Fixture configuration", MANIFEST, DIALECTS, *sorted(configs))

    def run_command(self, *args, expected=0, text=None, **kwargs):
        result = subprocess.run(
            args, cwd=self.repo, capture_output=True, text=True, timeout=25, **kwargs,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        if text is not None:
            self.assertIn(text, output)
        return result.stdout

    def git(self, *args, **kwargs):
        return self.run_command("/usr/bin/git", *args, **kwargs).strip()

    def put(self, path, content):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        return file

    def commit(self, message, *paths):
        self.git("add", "--", *paths)
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-F", "-", input=message + "\n")
        return self.git("rev-parse", "HEAD")

    def formatter(self, *args, **kwargs):
        return self.run_command(sys.executable, FORMATTER, *args, **kwargs)

    def linter(self, language, *args, **kwargs):
        return self.run_command(sys.executable, LINTER, "--language", language, *args, **kwargs)


class FormattingCases(RepoCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = FORMAT["verify_tools"](ROOT)

    def formatter(self, *args, expected=0, text=None):
        if "--tools-prefix" in args or "diff" in args:
            return super().formatter(*args, expected=expected, text=text)
        # Exercise the CLI with the real tools. Reuse verification within
        # this fixture process so the individual cases need no repeated scan.
        out = io.StringIO()
        error = io.StringIO()
        cwd = Path.cwd()
        main = FORMAT["main"]
        try:
            os.chdir(self.repo)
            with (patch.object(sys, "argv", [str(FORMATTER), *args]),
                  patch.dict(main.__globals__, verify_tools=lambda *args: self.tools),
                  redirect_stdout(out), redirect_stderr(error)):
                result = main()
        except SystemExit as failure:
            result = failure.code
        except (OSError, ValueError) as failure:
            result = 1
            error.write(str(failure))
        finally:
            os.chdir(cwd)
        self.assertEqual(result, expected, out.getvalue() + error.getvalue())
        if text:
            self.assertIn(text, out.getvalue() + error.getvalue())
        return out.getvalue()

    def test_all_five_new_source_families_discovered_without_policy_edits(self):
        initial_configs = self.git("ls-tree", "-r", "HEAD")
        for path, content in FIXTURES.values():
            self.put(path, content)
        self.put("untracked.cpp", "int f(){return 9;}\n")
        self.commit("Add ordinary sources", *(path for path, _ in FIXTURES.values()))
        self.formatter("--mode", "check", expected=1, text="5 formatting differences")
        self.assertEqual(self.git("status", "--porcelain"), "?? untracked.cpp")
        self.formatter("--mode", "fix", text="5 formatting differences")
        self.formatter("--mode", "check", text="0 formatting differences")
        for path, content in FIXTURES.values():
            with self.subTest(path=path):
                self.assertNotEqual((self.repo / path).read_text(), content)
        self.assertEqual((self.repo / "untracked.cpp").read_text(), "int f(){return 9;}\n")
        self.assertTrue(set(initial_configs.splitlines()) <= set(self.git("ls-tree", "-r", "HEAD").splitlines()))
        self.assertEqual(set(self.git("diff", "--name-only").splitlines()),
                         {path for path, _ in FIXTURES.values()})

    def test_staged_blob_and_diff_keep_worktree_and_index_intact(self):
        path = "thing's file.py"
        self.put(path, "value = 1\n")
        base = self.commit("Add initial source", path)
        self.put(path, "value=2\n")
        self.git("add", "--", path)
        self.put(path, "value = 3\n")
        self.formatter("--language", "python", "--scope", "staged", expected=1, text=path)
        self.formatter("--language", "python", "--scope", "changed", "--base", base)
        patch_text = self.formatter("--language", "python", "--scope", "staged",
                                    "--mode", "diff", expected=1)
        self.assertIn("-value=2\n+value = 2\n", patch_text)
        self.assertEqual(self.git("show", f":{path}"), "value=2")
        self.assertEqual((self.repo / path).read_text(), "value = 3\n")

    def test_staged_exclusions_come_from_the_index(self):
        self.put("new.py", "value=2\n")
        self.git("add", "--", "new.py")
        self.put(MANIFEST, "permanent\tnew.py\tunstaged suppression\n")
        self.formatter("--language", "python", "--scope", "staged", expected=1, text="new.py")

    def test_deleted_renamed_paths_and_historical_blob(self):
        self.put("old.py", "value=2\n")
        self.put("gone.py", "other=3\n")
        left = self.commit("Add two sources", "old.py", "gone.py")
        self.git("mv", "old.py", "new.py")
        self.git("rm", "gone.py")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-F", "-", input="Move source\n")
        right = self.git("rev-parse", "HEAD")
        (self.repo / "new.py").unlink()
        output = self.formatter("--language", "python", "--scope", "changed",
                                "--rev-range", f"{left}..{right}", expected=1, text="new.py")
        self.assertNotIn("gone.py", output)
        self.assertNotIn("old.py", output)

    def test_missing_base_empty_diff_and_outside_request_are_errors(self):
        self.formatter("--scope", "changed", expected=2, text="requires --base")
        self.formatter("--scope", "changed", "--base", "nonexistent", expected=1)
        self.formatter("--language", "python", "--scope", "changed", "--base", "HEAD",
                       expected=1, text="no eligible files")
        self.formatter("--language", "python", "--scope", "paths", "--paths", "../other.py",
                       expected=1, text="invalid repository path")

    def test_dirty_file_preflight_checks_staged_and_unstaged_edits(self):
        for name in ("a-clean.py", "z-dirty.py"):
            self.put(name, "value=1\n")
        self.commit("Add sources", "a-clean.py", "z-dirty.py")
        self.put("z-dirty.py", "value=2\n")
        for stage in (False, True):
            if stage:
                self.git("add", "--", "z-dirty.py")
            self.formatter("--language", "python", "--mode", "fix", expected=1,
                           text="refusing to format dirty paths: z-dirty.py")
            self.assertEqual((self.repo / "a-clean.py").read_text(), "value=1\n")
        self.formatter("--language", "python", "--mode", "fix", "--allow-dirty")
        self.assertEqual((self.repo / "z-dirty.py").read_text(), "value = 2\n")
        self.assertEqual(self.git("show", ":z-dirty.py"), "value=2")

    def test_exclusions_and_symlink_targets_never_written(self):
        held = (MOPS, "generated/nested/new.py")
        for file in (*held, "directory/member.py", "substituted.py", "safe.py"):
            self.put(file, "value=1\n")
        target = self.root / "outside.py"
        target.write_text("unnamed=3\n")
        (self.repo / "tracked-link.py").symlink_to(target)
        self.commit("Add regular sources and a symlink", *held, "directory/member.py",
                    "substituted.py", "safe.py", "tracked-link.py")
        (self.repo / "substituted.py").unlink()
        (self.repo / "substituted.py").symlink_to(target)
        (self.repo / "directory").rename(self.root / "outside-directory")
        (self.repo / "directory").symlink_to(self.root / "outside-directory", target_is_directory=True)
        self.formatter("--language", "python", "--mode", "fix", "--allow-dirty",
                       text="1 eligible files")
        self.assertEqual(target.read_text(), "unnamed=3\n")
        self.assertEqual((self.root / "outside-directory/member.py").read_text(), "value=1\n")
        for file in held:
            self.assertEqual((self.repo / file).read_text(), "value=1\n")
        self.assertEqual((self.repo / "safe.py").read_text(), "value = 1\n")

    def test_hardlink_target_unchanged_and_mode_preserved(self):
        target = self.root / "external.py"
        target.write_text("value=1\n")
        target.chmod(0o751)
        path = self.repo / "local.py"
        os.link(target, path)
        self.commit("Add executable source", "local.py")
        self.formatter("--language", "python", "--mode", "fix")
        self.assertEqual(target.read_text(), "value=1\n")
        self.assertEqual(path.read_text(), "value = 1\n")
        self.assertEqual(path.stat().st_mode & 0o777, 0o751)

    def test_line_range_and_report_only(self):
        path = self.put("selected.cpp", "int a=1;\nint b=2;\n")
        self.commit("Add ranged source", path.name)
        self.formatter("--language", "cpp", "--mode", "check", "--report-only",
                       text="1 formatting differences")
        self.formatter("--language", "cpp", "--mode", "fix", "--line-range", "2:2")
        self.assertEqual(path.read_text(), "int a=1;\nint b = 2;\n")

    def test_prefix_refusal_and_xcode_version_mismatch(self):
        for prefix in (self.root / "missing", self.root / "unverified"):
            if prefix.name == "unverified":
                (prefix / "bin").mkdir(parents=True)
                rogue = prefix / "bin/ruff"
                rogue.write_text("#!/bin/sh\nprintf 'RUN_UNVERIFIED\\n'\n")
                rogue.chmod(0o755)
            result = self.formatter("--language", "python", "--tools-prefix", prefix, expected=1,
                                    text="Publish it with dependencies/build-lint-tools.sh")
            self.assertNotIn("RUN_UNVERIFIED", result)
        verify_swift = FORMAT["verify_swift"]
        with patch.dict(verify_swift.__globals__, invoke=lambda *args: b"6.4.5\n"):
            with self.assertRaisesRegex(ValueError, "6.4.4 is required"):
                verify_swift(self.repo)

    def test_shebang_and_sourced_bash_adapter(self):
        self.put("tools/sourced.sh", "items=( one two )\n")
        self.put("tools/command", "#!/usr/bin/env -S bash -e\nitems=( one two )\n")
        (self.repo / "tools/command").chmod(0o755)
        self.put(DIALECTS, "tools/sourced.sh\tbash\n")
        self.commit("Add Bash sources", DIALECTS, "tools/sourced.sh", "tools/command")
        self.formatter("--language", "shell", "--mode", "fix")
        self.assertIn("items=(one two)", (self.repo / "tools/sourced.sh").read_text())
        self.assertIn("items=(one two)", (self.repo / "tools/command").read_text())


class EquivalenceCases(RepoCase):
    def test_language_equivalence_mutants(self):
        cases = (
            ("cpp", '#define A(x) x\nint f(){return A(1);}\n',
             '#define A(x) x\nint f() { return A(1); }\n',
             '#define A (x) x\nint f() { return A(1); }\n'),
            ("cpp", 'const char* a = "a b";\n', 'const char *a="a b";\n',
             'const char *a="ab";\n'),
            ("cmake", 'SeT(  a [=[x y]=] )\n', 'set(a [=[x y]=])\n',
             'set(a [=[xy]=])\n'),
            ("cmake", 'set(a  -DNAME="a b")\n', 'set(a -DNAME="a b")\n',
             'set(a -DNAME= "a b")\n'),
            ("python", "a=1  # noqa: F841\nb=2\n", "a = 1  # noqa: F841\n\nb = 2\n",
             "a = 1\nb = 2  # noqa: F841\n"),
            ("shell", "#!/bin/sh\ncat <<EOF\na b\nEOF\n",
             "#!/bin/sh\ncat  <<EOF\na b\nEOF\n", "#!/bin/sh\ncat <<EOF\nab\nEOF\n"),
            ("swift", "let action = handler(value)\n", "let action = handler( value )\n",
             "let action = handler\n(value)\n"),
            ("swift", '// swift-tools-version: 6.0\nlet a = """\n a\n """\n',
             '// swift-tools-version: 6.0\nlet a = "a"\n',
             '// swift-tools-version: 5.9\nlet a = "a"\n'),
        )
        for family, original, formatting, mutant in cases:
            with self.subTest(family=family, original=original):
                tool = ROOT / f"tools/style/verify-{family}-equivalence.py"
                before = self.put("before", original)
                after = self.put("after", formatting)
                self.run_command(sys.executable, tool, before, after, text="equivalent")
                self.put("after", mutant)
                self.run_command(sys.executable, tool, before, after, expected=1,
                                 text="differ beyond formatting")


class LintCases(RepoCase):
    def test_all_four_linters_report_new_findings(self):
        fixtures = {
            "python": ("fresh.py", "import math\n"),
            "swift": ("fresh.swift", "let unused = [].count == 0\n"),
            "shell": ("fresh.sh", '#!/bin/sh\nunused=hi\necho hello\n'),
            "markdown": ("fresh.md", "Title\n=====\n\n```\ncode\n```\n"),
        }
        for family, (path, data) in fixtures.items():
            with self.subTest(family=family):
                name = f"tools/style/baselines/{family}.tsv"
                self.put(name, "")
                self.put(path, data)
                self.commit("Add lint source", path, name)
                self.linter(family, expected=1, text=f"{path}:")

    def test_baseline_moves_shrinks_rejects_replacement_and_growth(self):
        path = "case.py"
        name = "tools/style/baselines/python.tsv"
        self.put(path, "import math\n")
        self.commit("Add finding", path)
        content = self.linter("python", "--initialize")
        self.put(name, content)
        self.commit("Enroll allowance", name)
        self.put(path, "\nimport math\n")
        self.linter("python", text="0 new, 0 stale")
        self.put(path, "import os\n")
        self.linter("python", expected=1, text="1 new, 1 stale")
        self.put(path, "value = 1\n")
        self.linter("python", expected=1, text="0 new, 1 stale")
        reduced = self.linter("python", "--prune")
        self.put(name, reduced)
        self.commit("Remove stale allowance", name)
        self.linter("python", text="0 new, 0 stale")
        self.put(path, "import math\n")
        self.put(name, content)
        self.linter("python", expected=1, text="working baseline grew")
        self.commit("Restore old allowance", path, name)
        self.linter("python", expected=1, text="committed baseline grew")

    def test_baseline_rejects_absolute_and_parent_paths(self):
        for path in ("/outside.py", "../outside.py"):
            self.put("tools/style/baselines/python.tsv",
                     f"{path}\tF401\t{'0' * 64}\t1\n")
            self.linter("python", expected=1, text="invalid repository path")

    def test_lint_excludes_corpus_script_and_tree(self):
        for path in (MOPS, "generated/new.py", "fresh.py"):
            self.put(path, "import math\n" if path != "fresh.py" else "value = 1\n")
        baseline = "tools/style/baselines/python.tsv"
        self.put(baseline, "")
        self.commit("Add new source and held files", MOPS, "generated/new.py", "fresh.py", baseline)
        self.linter("python", text="checked 1 files, 0 findings")


class BranchCases(RepoCase):
    def test_diverged_overlapping_history_keeps_both_refs_and_scope(self):
        self.put("sweep/overlap.py", "value = 0\n")
        self.put("sweep/upstream.py", "value=0\n")
        self.put("elsewhere/edit.py", "value = 0\n")
        base = self.commit("Add initial sources", "sweep/overlap.py", "sweep/upstream.py",
                           "elsewhere/edit.py")
        self.git("switch", "-c", "topic")
        self.put("sweep/overlap.py", "value=7\n")
        self.commit("Topic edits overlap", "sweep/overlap.py")
        self.put("elsewhere/edit.py", "value=8\n")
        topic = self.commit("Topic edits elsewhere", "elsewhere/edit.py")
        self.git("switch", "main")
        self.put("sweep/overlap.py", "value = 2\n")
        self.commit("Main edits overlap", "sweep/overlap.py")
        self.put("sweep/upstream.py", "value = 0\n")
        main = self.commit("Main sweeps its sources", "sweep/upstream.py")
        self.git("switch", "topic")
        self.run_command(ROOT / "scripts/reformat-branch.sh", "main", "python", "sweep")
        self.assertEqual(self.git("rev-parse", "HEAD"), topic)
        self.assertEqual(self.git("rev-parse", "main"), main)
        self.assertEqual(self.git("merge-base", "main", "topic"), base)
        self.assertEqual(self.git("diff", "--name-only"), "sweep/overlap.py")
        self.assertEqual((self.repo / "sweep/overlap.py").read_text(), "value = 7\n")


class WorkflowCases(unittest.TestCase):
    def test_style_workflow_and_unit_are_isolated(self):
        pattern = ("^style-(format-(cpp|swift|python|cmake|shell)|"
                   "lint-(swift|python|shell|markdown)|runner-(formatting|lint)-fixtures|"
                   "reformat-branch-fixture|workflow-isolation)$")
        style = subprocess.check_output(
            ["ctest", "--test-dir", BUILD, "-N", "--no-tests=error", "-R", pattern,
             "--show-only=json-v1"], cwd=ROOT, timeout=10,
        )
        self.assertEqual(len(json.loads(style)["tests"]), 13)
        presets = json.loads((ROOT / "CMakePresets.json").read_text())
        style_configures = [
            p["name"] for p in presets["configurePresets"]
            if p.get("cacheVariables", {}).get("UML_BUILD_STYLE_TESTS")
        ]
        self.assertEqual(style_configures, ["macos-style"])
        unit = BUILD.with_name("macos-unit")
        if (unit / "CTestTestfile.cmake").is_file():
            listed = subprocess.check_output(
                ["ctest", "--test-dir", unit, "-N", "--no-tests=error",
                 "--show-only=json-v1"], cwd=ROOT, timeout=10,
            )
            self.assertFalse(any(test["name"].startswith("style-")
                                 for test in json.loads(listed)["tests"]))


if __name__ == "__main__":
    group, build_dir = sys.argv[1:]
    BUILD = Path(build_dir).resolve()
    groups = {
        "runner-formatting-fixtures": (FormattingCases, EquivalenceCases),
        "runner-lint-fixtures": (LintCases,),
        "reformat-branch-fixture": (BranchCases,),
        "workflow-isolation": (WorkflowCases,),
    }
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(case)
                               for case in groups[group])
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
