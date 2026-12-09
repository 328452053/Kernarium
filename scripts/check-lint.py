#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Check pinned lint diagnostics against shrink-only, repository-relative allowances."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

FORMAT = runpy.run_path(str(Path(__file__).with_name("check-formatting.py")))
Selection = FORMAT["Selection"]
invoke = FORMAT["invoke"]
git = FORMAT["git"]
POLICY = FORMAT["POLICY"]
CONFIG = {"python": "ruff.toml", "swift": ".swiftlint.yml",
          "shell": ".shellcheckrc", "markdown": ".rumdl.toml"}
HEADER = ("# SPDX-License-Identifier: GPL-2.0-or-later\n"
          "# path\trule\tsource fingerprint\tcount\n")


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
        # Omit positions so moving an unchanged finding does not renew its
        # allowance. Include its source and message so a different finding
        # with the same rule and path cannot take over the old allowance.
        snippet = lines[line - 1].strip() if line and 1 <= line <= len(lines) else b""
        fingerprint = hashlib.sha256(message.encode() + b"\0" + snippet).hexdigest()
        key = (path, rule, fingerprint)
        counts[key] += 1
        locations[key].append((line, message))
    return len(jobs), counts, locations


def baseline(text):
    entries = Counter()
    for number, fields in POLICY["table"](text):
        if len(fields) != 4:
            raise ValueError(f"baseline line {number}: expected path, rule, fingerprint and count")
        path, rule, fingerprint, count = fields
        POLICY["normalized"](path)
        key = (path, rule, fingerprint)
        if (key in entries or not re.fullmatch(r"[A-Za-z0-9_-]+", rule)
                or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
                or not re.fullmatch(r"[1-9][0-9]*", count)):
            raise ValueError(f"baseline line {number}: invalid or duplicate entry")
        entries[key] = int(count)
    return entries


def committed_baseline(root, ref, filename):
    # A revision lacking the file is the initial enrollment point.
    if not git(root, "ls-tree", "-z", ref, "--", filename):
        return None
    return baseline(git(root, "show", f"{ref}:{filename}").decode())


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
    if allowances - tracked:
        raise ValueError(f"{filename}: working baseline grew relative to HEAD")
    parent = git(root, "log", "--first-parent", "-1", "--format=%P", "--", filename).split()
    if parent:
        previous = previously_committed(root, parent[0].decode(), filename)
        if previous is not None and tracked - previous:
            raise ValueError(f"{filename}: committed baseline grew relative to its previous version")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--language", required=True, choices=CONFIG)
    parser.add_argument("--tools-prefix")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--initialize", action="store_true",
                        help="print initial baseline to stdout when the baseline is absent")
    output.add_argument("--prune", action="store_true",
                        help="print a smaller baseline to stdout if there are no new findings")
    args = parser.parse_args()
    root = Path(os.fsdecode(git(Path.cwd(), "rev-parse", "--show-toplevel").rstrip(b"\n")))
    filename = f"tools/style/baselines/{args.language}.tsv"
    tools = FORMAT["verify_tools"](root, args.tools_prefix)
    selection = Selection(root)
    if args.initialize:
        if ((root / filename).exists() or (root / filename).is_symlink()
                or previously_committed(root, "HEAD", filename) is not None):
            raise ValueError(f"{filename}: baseline already exists")
        allowances = Counter()
    else:
        allowances = baseline(POLICY["read_text"](root, filename))
        verify_shrinkage(root, filename, allowances)
    size, current, locations = collect(selection, tools, args.language)
    new = current - allowances
    stale = allowances - current
    if args.initialize or (args.prune and not new):
        print(HEADER + "".join("\t".join((*key, str(count))) + "\n"
                               for key, count in sorted(current.items())), end="")
        return 0
    for (path, rule, fingerprint), count in sorted(new.items()):
        for line, message in locations[path, rule, fingerprint][-count:]:
            print(f"{path}:{line}: {rule}: {message}")
    for (path, rule, fingerprint), count in sorted(stale.items()):
        print(f"{path}: stale baseline for {rule} ({fingerprint}, {count})")
    print(f"{args.language}: checked {size} files, {sum(current.values())} findings, "
          f"{sum(new.values())} new, {sum(stale.values())} stale")
    return int(bool(new or stale))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        sys.exit(f"check-lint: {error}")
