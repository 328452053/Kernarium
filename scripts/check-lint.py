#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Check pinned lint diagnostics against shrink-only, path-independent allowances."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys

FORMAT = runpy.run_path(str(Path(__file__).with_name("check-formatting.py")))
Selection = FORMAT["Selection"]
invoke = FORMAT["invoke"]
git = FORMAT["git"]
POLICY = FORMAT["POLICY"]
CONFIG = {"python": "ruff.toml", "swift": ".swiftlint.yml",
          "shell": ".shellcheckrc", "markdown": ".rumdl.toml"}
BASELINES = {language: f"tools/style/baselines/{language}.tsv" for language in CONFIG}
HEADER = ("# SPDX-License-Identifier: GPL-2.0-or-later\n"
          "# rule\tsource fingerprint\tcount\n")
LEGACY_COLUMNS = "# path\trule\tsource fingerprint\tcount"
POSITIONS = re.compile(r"\b(lines?|columns?)\s+\d+(?:[:-]\d+)?", re.IGNORECASE)
COORDINATES = re.compile(r"(?<=<path>):\d+(?::\d+)?\b|:\d+:\d+\b")
FILE_REFERENCES = re.compile(
    r"""(?<![\w./-])(?:(?:\.{1,2}|[\w.-]+)?/[^\s`'":]+"""
    r"""|[\w.-]+\.(?:pyi?|swift|sh|md|cmake|json|toml|ya?ml)\b)"""
)
QUOTED_PATHS = re.compile(r"""([`'"])(?:[^\n`'"]*/[^\n`'"]+)\1""")
SOURCED_PATH = re.compile(r"(?<=Not following: ).*?(?= was not specified as input)")


def batches(paths):
    # Stay below the exec argument limit even with long repository paths.
    batch = []
    size = 0
    for path in paths:
        length = len(os.fsencode(path)) + 16
        if batch and size + length > 48_000:
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += length
    if batch:
        yield batch


def diagnostics(selection, tools, language, jobs):
    config = selection.config(CONFIG[language])
    commands = {
        "python": [tools / "ruff", "check", "--no-cache", "--no-fix", "--no-fix-only",
                   "--no-respect-gitignore", "--no-force-exclude", "--output-format", "json",
                   "--config", config],
        "swift": [tools / "swiftlint", "lint", "--quiet", "--no-cache",
                  "--config", config, "--reporter", "json"],
        "shell": [tools / "shellcheck", "--rcfile=" + config, "--format=json1"],
        "markdown": [tools / "rumdl", "check", "--no-cache", "--no-code-block-tools",
                     "--deny-config-warnings", "--no-exclude", "--config", config,
                     "--output-format", "json"],
    }
    groups = defaultdict(list)
    for path, _, dialect in jobs:
        POLICY["regular_path"](selection.root, path)
        groups[dialect].append("./" + path)
    for dialect, paths in groups.items():
        command = commands[language].copy()
        if dialect:
            command.append("--shell=" + dialect)
        for batch in batches(paths):
            output = invoke([*command, "--", *batch], selection.root,
                            accepted=(0, 1, 2) if language == "swift" else (0, 1))
            findings = json.loads(output)
            if language == "shell":
                findings = findings["comments"]
            if not isinstance(findings, list):
                raise ValueError(f"invalid {language} linter output")
            yield from findings


def finding_fields(diagnostic, language):
    if language == "python":
        return (diagnostic["filename"], diagnostic["code"], diagnostic["message"],
                diagnostic["location"]["row"])
    if language == "swift":
        return (diagnostic["file"], diagnostic["rule_id"], diagnostic["reason"],
                diagnostic["line"])
    if language == "shell":
        return (diagnostic["file"], f"SC{diagnostic['code']}", diagnostic["message"],
                diagnostic["line"])
    return (diagnostic["file"], diagnostic["rule"], diagnostic["message"],
            diagnostic["line"])


def without_location(message):
    # A tool can include coordinates in the diagnostic prose as well as in
    # its structured location fields. ShellCheck can also name sourced files.
    message = SOURCED_PATH.sub("<path>", message)
    message = QUOTED_PATHS.sub("<path>", message)
    message = FILE_REFERENCES.sub("<path>", message)
    message = COORDINATES.sub("", message)
    return POSITIONS.sub(r"\1 <position>", message)


def collect(selection, tools, language):
    jobs = list(selection.select([language]))
    selected = {path for path, _, _ in jobs}
    sources = {}
    counts = Counter()
    locations = defaultdict(list)
    for finding in diagnostics(selection, tools, language, jobs):
        filename, rule, message, line = finding_fields(finding, language)
        path = Path(filename)
        if path.is_absolute():
            path = path.relative_to(selection.root)
        path = POLICY["normalized"](path.as_posix())
        if path not in selected:
            raise ValueError(f"diagnostic from outside selected files: {path}")
        if not rule:
            raise ValueError(f"{path}:{line}: linter could not parse source: {message}")
        if path not in sources:
            sources[path] = selection.read(path).splitlines()
        lines = sources[path]
        # Count identical findings separately. The key follows the finding
        # through a rename, while the real path and position stay in reports.
        snippet = lines[line - 1].strip() if line and 1 <= line <= len(lines) else b""
        description = without_location(message)
        fingerprint = hashlib.sha256(description.encode() + b"\0" + snippet).hexdigest()
        key = (rule, fingerprint)
        counts[key] += 1
        locations[key].append((path, line, message))
    return len(jobs), counts, locations


def baseline(text, *, legacy=False):
    entries = Counter()
    for number, fields in POLICY["table"](text):
        if len(fields) != (4 if legacy else 3):
            raise ValueError(f"baseline line {number}: invalid number of fields")
        if legacy:
            path, *fields = fields
            POLICY["normalized"](path)
        rule, fingerprint, count = fields
        key = (path, rule, fingerprint) if legacy else (rule, fingerprint)
        if (key in entries or not re.fullmatch(r"[A-Za-z0-9_-]+", rule)
                or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
                or not re.fullmatch(r"[1-9][0-9]*", count)):
            raise ValueError(f"baseline line {number}: invalid or duplicate entry")
        entries[key] = int(count)
    return entries


def committed_baseline(root, ref, filename):
    if not git(root, "ls-tree", "-z", ref, "--", filename):
        return None
    text = git(root, "show", f"{ref}:{filename}").decode()
    return baseline(text, legacy=LEGACY_COLUMNS in text.splitlines())


def by_rule(entries):
    counts = Counter()
    for key, count in entries.items():
        counts[key[-2]] += count
    return counts


def grew(current, previous):
    if previous is None:
        return False
    if not any(len(key) == 3 for key in current) and any(len(key) == 3 for key in previous):
        # One schema migration changes every digest. Cap enrollment at the
        # old committed per-rule totals until the new identities take over.
        return bool(by_rule(current) - by_rule(previous))
    return bool(current - previous)


def previously_committed(root, ref, filename):
    previous = git(root, "log", "--first-parent", "--diff-filter=AM", "-1",
                   "--format=%H", ref, "--", filename).decode().strip()
    return committed_baseline(root, previous, filename) if previous else None


def verify_shrinkage(root, filename, allowances):
    tracked = committed_baseline(root, "HEAD", filename)
    if tracked is None:
        if previously_committed(root, "HEAD", filename) is not None:
            raise ValueError(f"{filename}: committed baseline was deleted")
        return
    if grew(allowances, tracked):
        raise ValueError(f"{filename}: working baseline grew relative to HEAD")
    parents = git(root, "log", "--first-parent", "-1", "--format=%P", "--", filename).split()
    tip_parents = git(root, "show", "-s", "--format=%P", "HEAD").split()
    if len(tip_parents) > 1:
        parents.extend(tip_parents)
    for parent in dict.fromkeys(parents):
        previous = previously_committed(root, parent.decode(), filename)
        if grew(tracked, previous):
            raise ValueError(f"{filename}: committed baseline grew relative to its previous version")


def merge_allowances(root, filename):
    if not git(root, "ls-files", "--unmerged", "-z", "--", filename):
        return None
    # Both sides must still allow a finding. The conflicted working file is
    # only used as the expected bytes for the atomic replacement.
    ours = baseline(git(root, "show", f":2:{filename}").decode())
    theirs = baseline(git(root, "show", f":3:{filename}").decode())
    return ours & theirs


def render(entries):
    return HEADER + "".join("\t".join((*key, str(count))) + "\n"
                            for key, count in sorted(entries.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--language", required=True, choices=CONFIG)
    parser.add_argument("--tools-prefix")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--initialize", action="store_true",
                        help="print initial baseline to stdout when the baseline is absent")
    output.add_argument("--refresh", action="store_true",
                        help="atomically remove stale allowances in place")
    args = parser.parse_args()
    root = Path(os.fsdecode(git(Path.cwd(), "rev-parse", "--show-toplevel").rstrip(b"\n")))
    filename = BASELINES[args.language]
    tools = FORMAT["verify_tools"](root, args.tools_prefix)
    selection = Selection(root, ignore_unmerged=BASELINES.values())
    refresh_args = ["python3", "scripts/check-lint.py", "--language", args.language, "--refresh"]
    if args.tools_prefix:
        refresh_args.extend(("--tools-prefix", args.tools_prefix))
    refresh = shlex.join(refresh_args)
    original = None
    merging = False
    if args.initialize:
        if ((root / filename).exists() or (root / filename).is_symlink()
                or previously_committed(root, "HEAD", filename) is not None):
            raise ValueError(f"{filename}: baseline already exists")
        allowances = Counter()
    else:
        original = POLICY["regular_path"](root, filename).read_bytes()
        allowances = merge_allowances(root, filename)
        merging = allowances is not None
        if merging and not args.refresh:
            raise ValueError(f"{filename}: baseline merge conflict. Refresh with: {refresh}")
        if not merging:
            allowances = baseline(original.decode())
        verify_shrinkage(root, filename, allowances)
    size, current, locations = collect(selection, tools, args.language)
    new = current - allowances
    stale = allowances - current
    if args.initialize:
        print(render(current), end="")
        return 0
    if args.refresh and not new:
        updated = render(current).encode()
        if updated != original:
            FORMAT["replace_source"](root, filename, original, updated)
        print(f"{filename}: refreshed {sum(stale.values())} stale allowances"
              + (" and resolved baseline contents" if merging else ""))
        return 0
    for (rule, fingerprint), count in sorted(new.items()):
        occurrences = sorted(locations[rule, fingerprint])
        if count < len(occurrences):
            print(f"{rule}: {count} additional findings among these identical occurrences")
        for path, line, message in occurrences:
            print(f"{path}:{line}: {rule}: {message}")
    for (rule, fingerprint), count in sorted(stale.items()):
        print(f"{filename}: stale baseline for {rule} ({fingerprint}, {count})")
    if stale and not new:
        print(f"Refresh with: {refresh}")
    print(f"{args.language}: checked {size} files, {sum(current.values())} findings, "
          f"{sum(new.values())} new, {sum(stale.values())} stale")
    return int(bool(new or stale))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        sys.exit(f"check-lint: {error}")
