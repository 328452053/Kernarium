#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Check pinned lint diagnostics against shrink-only, path-independent allowances."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import tempfile

FORMAT = runpy.run_path(str(Path(__file__).with_name("check-formatting.py")))
Selection = FORMAT["Selection"]
invoke = FORMAT["invoke"]
git = FORMAT["git"]
POLICY = FORMAT["POLICY"]
CONFIG = {
    "python": "ruff.toml",
    "swift": ".swiftlint.yml",
    "shell": ".shellcheckrc",
    "markdown": ".rumdl.toml",
}
BASELINES = {language: f"tools/style/baselines/{language}.tsv" for language in CONFIG}
HEADER = "# SPDX-License-Identifier: GPL-2.0-or-later\n# rule\tsource fingerprint\tcount\n"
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
        "python": [
            tools / "ruff",
            "check",
            "--no-cache",
            "--no-fix",
            "--no-fix-only",
            "--no-respect-gitignore",
            "--no-force-exclude",
            "--output-format",
            "json",
            "--config",
            config,
        ],
        "swift": [
            tools / "swiftlint",
            "lint",
            "--quiet",
            "--no-cache",
            "--config",
            config,
            "--reporter",
            "json",
        ],
        "shell": [tools / "shellcheck", "--rcfile=" + config, "--format=json1"],
        "markdown": [
            tools / "rumdl",
            "check",
            "--no-cache",
            "--no-code-block-tools",
            "--deny-config-warnings",
            "--no-exclude",
            "--config",
            config,
            "--output-format",
            "json",
        ],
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
            output = invoke(
                [*command, "--", *batch],
                selection.root,
                accepted=(0, 1, 2) if language == "swift" else (0, 1),
            )
            findings = json.loads(output)
            if language == "shell":
                findings = findings["comments"]
            if not isinstance(findings, list):
                raise ValueError(f"invalid {language} linter output")
            yield from findings


def finding_fields(diagnostic, language):
    if language == "python":
        return (
            diagnostic["filename"],
            diagnostic["code"],
            diagnostic["message"],
            diagnostic["location"]["row"],
        )
    if language == "swift":
        return (diagnostic["file"], diagnostic["rule_id"], diagnostic["reason"], diagnostic["line"])
    if language == "shell":
        return (
            diagnostic["file"],
            f"SC{diagnostic['code']}",
            diagnostic["message"],
            diagnostic["line"],
        )
    return (diagnostic["file"], diagnostic["rule"], diagnostic["message"], diagnostic["line"])


def without_location(message):
    # A tool can include coordinates in the diagnostic prose as well as in
    # its structured location fields. ShellCheck can also name sourced files.
    message = SOURCED_PATH.sub("<path>", message)
    message = QUOTED_PATHS.sub("<path>", message)
    message = FILE_REFERENCES.sub("<path>", message)
    message = COORDINATES.sub("", message)
    return POSITIONS.sub(r"\1 <position>", message)


def scratch_parent(root):
    build = root / ".build"
    if build.is_dir():
        return build
    if os.access(root.parent, os.W_OK):
        return root.parent
    return None


def git_blobs(root, rev, paths):
    if not paths:
        return {}
    query = "".join(f"{rev}:{path}\n" for path in paths).encode()
    raw = subprocess.run(
        ["/usr/bin/git", "cat-file", "--batch"],
        cwd=root,
        input=query,
        capture_output=True,
        timeout=30,
        check=True,
    ).stdout
    blobs = {}
    offset = 0
    for path in paths:
        newline = raw.find(b"\n", offset)
        if newline < 0:
            raise ValueError(f"truncated git cat-file response for {rev}:{path}")
        header = raw[offset:newline].decode()
        offset = newline + 1
        parts = header.split()
        if len(parts) != 3 or parts[1] != "blob":
            raise ValueError(f"expected blob at {rev}:{path}, got: {header}")
        size = int(parts[2])
        blobs[path] = raw[offset : offset + size]
        offset += size + 1
    return blobs


def collect_for(
    root,
    tools,
    language,
    jobs,
    *,
    rev=None,
    config_bytes=None,
    config_path=None,
    blob_overrides=None,
):
    if not jobs:
        return 0, Counter(), {}, {}
    selected = {path for path, _, _ in jobs}
    sources = {}
    counts = Counter()
    locations = defaultdict(list)
    grouped = defaultdict(Counter)
    config_name = CONFIG[language]

    if rev is not None:
        all_paths = [config_name, *(path for path, _, _ in jobs)]
        blobs = git_blobs(root, rev, all_paths)
        config_data = blobs.pop(config_name)
        if blob_overrides:
            blobs.update(
                {path: blob_overrides[path] for path in selected if path in blob_overrides}
            )
        # Ruff resolves top-level first-party packages against directories in
        # the project root; mirror tracked directories so snapshot runs match
        # whole-tree runs (including case-insensitive matches on macOS).
        tracked_dirs = [
            os.fsdecode(directory)
            for directory in git(root, "ls-tree", "-d", "-r", "--name-only", "-z", rev).split(b"\0")
            if directory
        ]
    else:
        blobs = None
        config_data = config_bytes
        tracked_dirs = []

    with (
        tempfile.TemporaryDirectory(dir=scratch_parent(root), prefix="check-lint-")
        if rev is not None
        else nullcontext()
    ) as temp_dir:
        if rev is not None:
            work_root = Path(temp_dir)
            (work_root / config_name).write_bytes(config_data)
            for directory in tracked_dirs:
                (work_root / POLICY["normalized"](directory)).mkdir(parents=True, exist_ok=True)
            for path, data in blobs.items():
                destination = work_root / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
            selection_or_cfg = work_root / config_name
            rel_prefix = (
                work_root.relative_to(root).as_posix() + "/"
                if work_root.is_relative_to(root)
                else ""
            )
            abs_work = work_root.resolve()
        else:
            work_root = root
            selection_or_cfg = (
                Path(config_path) if config_path else POLICY["regular_path"](root, config_name)
            )
            rel_prefix = ""
            abs_work = root.resolve()

        class SnapshotSelection:
            def __init__(self, root_dir, config_file):
                self.root = root_dir
                self._config = str(config_file)

            def config(self, _path):
                return self._config

            def read(self, path):
                if blobs is not None:
                    return blobs[path]
                return POLICY["regular_path"](self.root, path).read_bytes()

        active_selection = SnapshotSelection(work_root, selection_or_cfg)
        for finding in diagnostics(active_selection, tools, language, jobs):
            filename, rule, message, line = finding_fields(finding, language)
            path = Path(filename)
            if path.is_absolute():
                if path.is_relative_to(abs_work):
                    path = path.relative_to(abs_work)
                elif path.is_relative_to(work_root):
                    path = path.relative_to(work_root)
                elif path.is_relative_to(root):
                    path = path.relative_to(root)
            posix_path = path.as_posix()
            if rel_prefix and posix_path.startswith(rel_prefix):
                posix_path = posix_path[len(rel_prefix) :]
            path = POLICY["normalized"](posix_path)
            if path not in selected:
                raise ValueError(f"diagnostic from outside selected files: {path}")
            if not rule:
                raise ValueError(f"{path}:{line}: linter could not parse source: {message}")
            if path not in sources:
                sources[path] = active_selection.read(path).splitlines()
            lines = sources[path]
            # Count identical findings separately. The key follows the finding
            # through a rename, while the real path and position stay in reports.
            snippet = lines[line - 1].strip() if line and 1 <= line <= len(lines) else b""
            description = without_location(message)
            fingerprint = hashlib.sha256(description.encode() + b"\0" + snippet).hexdigest()
            key = (rule, fingerprint)
            counts[key] += 1
            locations[key].append((path, line, message))
            grouped[path, rule, description][fingerprint] += 1
    return len(jobs), counts, locations, grouped


def collect(selection, tools, language):
    jobs = list(selection.select([language]))
    size, counts, locations, _ = collect_for(
        selection.root,
        tools,
        language,
        jobs,
        config_path=selection.config(CONFIG[language]),
    )
    return size, counts, locations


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
        if (
            key in entries
            or not re.fullmatch(r"[A-Za-z0-9_-]+", rule)
            or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
            or not re.fullmatch(r"[1-9][0-9]*", count)
        ):
            raise ValueError(f"baseline line {number}: invalid or duplicate entry")
        entries[key] = int(count)
    return entries


def baseline_blob(root, oid):
    text = git(root, "cat-file", "blob", oid).decode()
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


def ignore_revs(root, rev="HEAD"):
    if not git(root, "ls-tree", "-z", rev, "--", ".git-blame-ignore-revs"):
        return set()
    revs = set()
    for raw in git(root, "show", f"{rev}:.git-blame-ignore-revs").decode().splitlines():
        line = raw.split("#", 1)[0].strip()
        if line and re.fullmatch(r"[0-9a-fA-F]{40,64}", line):
            revs.add(line.lower())
    return revs


def committed_baseline(root, rev, filename, cache):
    key = (rev, filename)
    if key in cache:
        return cache[key]
    entry = git(root, "ls-tree", "-z", rev, "--", filename)
    if not entry:
        cache[key] = None
        return None
    oid = entry.split(b"\t", 1)[0].split()[2].decode()
    result = baseline_blob(root, oid)
    cache[key] = result
    return result


def rekey_transitions(root, tools, language, before_rev, after_rev):
    if language not in FORMAT["LANGUAGES"]:
        return []
    if after_rev is None:
        changed = FORMAT["diff_paths"](root, before_rev)
        label = "working tree"
    else:
        changed = FORMAT["diff_paths"](root, before_rev, after_rev)
        label = after_rev
    if not changed:
        return []
    guarded = {CONFIG[language], POLICY["MANIFEST"], POLICY["DIALECTS"]}
    if language in FORMAT["CONFIG"]:
        guarded.add(FORMAT["CONFIG"][language])
    for protected in sorted(guarded):
        if protected in changed:
            raise ValueError(f"{label}: re-key cannot modify {protected}")
    ordered = sorted(changed)
    before_selection = Selection(
        root,
        scope="all",
        rev_range=f"{before_rev}..{before_rev}",
        paths=ordered,
    )
    after_selection = Selection(
        root,
        scope="all",
        rev_range=(f"{after_rev}..{after_rev}" if after_rev is not None else None),
        paths=ordered,
    )
    before_jobs = [job for job in before_selection.select([language]) if job[0] in changed]
    after_jobs = [job for job in after_selection.select([language]) if job[0] in changed]
    if not before_jobs and not after_jobs:
        return []
    before_map = {job[0]: job for job in before_jobs}
    after_map = {job[0]: job for job in after_jobs}
    candidates = [
        before_map[path]
        for path in sorted(before_map.keys() & after_map.keys())
        if before_map[path] == after_map[path]
        and before_selection.tracked.get(path) == after_selection.tracked.get(path)
    ]
    if not candidates:
        return []
    if language == "swift":
        FORMAT["verify_swift"](root)
    fmt_config_name = FORMAT["CONFIG"].get(language)
    with (
        tempfile.TemporaryDirectory(dir=scratch_parent(root), prefix="check-lint-fmt-")
        if fmt_config_name
        else nullcontext()
    ) as temp_dir:
        if fmt_config_name:
            fmt_config_path = Path(temp_dir) / fmt_config_name
            fmt_config_path.write_bytes(
                git_blobs(root, before_rev, [fmt_config_name])[fmt_config_name]
            )
            fmt_config = str(fmt_config_path)
        else:
            fmt_config = None

        def is_formatter_only(job):
            try:
                _, _, formatted = FORMAT["format_one"](
                    before_selection,
                    tools,
                    job,
                    (),
                    fmt_config,
                )
            except ValueError:
                return False
            return after_selection.read(job[0]) == formatted

        with ThreadPoolExecutor(max_workers=4) as executor:
            flags = list(executor.map(is_formatter_only, candidates))
    fmt_jobs = [job for job, matched in zip(candidates, flags, strict=True) if matched]
    if not fmt_jobs:
        return []
    formatted_blobs = {job[0]: after_selection.read(job[0]) for job in fmt_jobs}
    _, _, _, before_groups = collect_for(root, tools, language, fmt_jobs, rev=before_rev)
    _, _, _, formatted_groups = collect_for(
        root,
        tools,
        language,
        fmt_jobs,
        rev=before_rev,
        blob_overrides=formatted_blobs,
    )
    _, _, _, after_groups = collect_for(root, tools, language, fmt_jobs, rev=after_rev)
    transitions = []
    for key in sorted(before_groups.keys() | formatted_groups.keys()):
        path, rule, _ = key
        before_fps = before_groups.get(key, Counter())
        fmt_fps = formatted_groups.get(key, Counter())
        if sum(fmt_fps.values()) > sum(before_fps.values()):
            raise ValueError(
                f"{label}: {path}: {rule} findings increased "
                f"({sum(before_fps.values())} -> {sum(fmt_fps.values())})"
            )
        common = before_fps & fmt_fps
        old_fps = before_fps - common
        new_fps = fmt_fps - common
        if old_fps or new_fps:
            transitions.append(
                (
                    Counter({(rule, fp): count for fp, count in old_fps.items()}),
                    Counter({(rule, fp): count for fp, count in new_fps.items()}),
                )
            )
    for key in sorted(formatted_groups.keys() | after_groups.keys()):
        path, rule, _ = key
        fmt_fps = formatted_groups.get(key, Counter())
        after_fps = after_groups.get(key, Counter())
        if sum(after_fps.values()) > sum(fmt_fps.values()):
            raise ValueError(
                f"{label}: {path}: {rule} findings increased "
                f"({sum(fmt_fps.values())} -> {sum(after_fps.values())})"
            )
        if after_fps - fmt_fps:
            raise ValueError(f"{label}: {path}: {rule} findings changed outside formatted source")
    return transitions


def verify_history_complete(root, filename):
    if git(root, "rev-parse", "--is-shallow-repository").strip() == b"true":
        raise ValueError(f"{filename}: shallow repository lacks full baseline ancestry")
    graft_candidates = [
        os.fsdecode(git(root, "rev-parse", "--git-path", "info/grafts").rstrip(b"\n"))
    ]
    env_graft = os.environ.get("GIT_GRAFT_FILE")
    if env_graft:
        graft_candidates.append(env_graft)
    for candidate in graft_candidates:
        graft_path = Path(candidate) if Path(candidate).is_absolute() else root / candidate
        if graft_path.is_file() and any(
            line.strip() and not line.lstrip().startswith("#")
            for line in graft_path.read_text(errors="replace").splitlines()
        ):
            raise ValueError(f"{filename}: graft file obscures baseline ancestry")
    replace_base = os.environ.get("GIT_REPLACE_REF_BASE", "refs/replace/")
    if git(root, "for-each-ref", replace_base).strip():
        raise ValueError(f"{filename}: replace refs obscure baseline ancestry")


def baseline_commits(root, filename):
    raw = git(
        root,
        "--no-replace-objects",
        "log",
        "--full-history",
        "-m",
        "--format=__COMMIT__%n%H %P%n",
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "-z",
        "HEAD",
        "--",
        filename,
    )
    commits = {}
    for chunk in raw.split(b"__COMMIT__\n")[1:]:
        header, _, rest = chunk.partition(b"\n")
        if not rest.strip(b"\0\n"):
            continue
        fields = header.decode().split()
        commit = fields[0]
        if commit not in commits:
            commits[commit] = tuple(fields[1:])
    return list(commits.items())


def commit_parents(root, rev):
    fields = (
        git(root, "--no-replace-objects", "rev-list", "--parents", "-n", "1", rev).decode().split()
    )
    return tuple(fields[1:])


def topo_sweeps_between(root, parent, commit, ignored):
    if not ignored:
        return []
    revs = (
        git(
            root,
            "--no-replace-objects",
            "rev-list",
            "--reverse",
            "--topo-order",
            f"{parent}..{commit}",
        )
        .decode()
        .splitlines()
    )
    return [rev for rev in revs if rev in ignored]


def apply_transitions(base, transitions, target):
    allowed = base.copy()
    for old_fps, new_fps in transitions:
        if old_fps <= allowed:
            allowed -= old_fps
            allowed += new_fps
        else:
            available = 0
            for key, count in old_fps.items():
                take = min(allowed[key], count)
                if take:
                    allowed[key] -= take
                    available += take
            for key, count in new_fps.items():
                give = min(available, target[key], count)
                if give:
                    allowed[key] += give
                    available -= give
    return +allowed


def verify_shrinkage(
    root, tools, language, filename, allowances, merge_cap=None, extra_ignored=None
):
    verify_history_complete(root, filename)
    history = baseline_commits(root, filename)
    entry = git(root, "ls-tree", "-z", "HEAD", "--", filename)
    if not entry:
        if history:
            raise ValueError(f"{filename}: committed baseline was deleted")
        return
    if not history:
        raise ValueError(f"{filename}: committed baseline history is unavailable")
    tracked_oid = entry.split(b"\t", 1)[0].split()[2].decode()
    tracked = baseline_blob(root, tracked_oid)
    cap = tracked if merge_cap is None else merge_cap
    if grew(allowances, cap):
        raise ValueError(f"{filename}: working baseline grew relative to HEAD")
    ignored = ignore_revs(root) | (extra_ignored or set())
    blob_cache = {}
    rekey_cache = {}
    for commit, parents in history:
        current = committed_baseline(root, commit, filename, blob_cache)
        if not parents and current:
            raise ValueError(f"{filename}: root commit {commit[:12]} lacks parent baseline history")
        for parent in parents:
            previous = committed_baseline(root, parent, filename, blob_cache)
            if previous is None:
                continue
            if current is None:
                raise ValueError(f"{filename}: committed baseline was deleted")
            if current == previous or not grew(current, previous):
                continue
            sweeps = topo_sweeps_between(root, parent, commit, ignored)
            if not sweeps or any(len(key) == 3 for key in previous):
                raise ValueError(
                    f"{filename}: committed baseline grew relative to an earlier version"
                )
            allowed = previous.copy()
            for sweep in sweeps:
                if sweep not in rekey_cache:
                    sweep_parents = commit_parents(root, sweep)
                    if len(sweep_parents) != 1:
                        raise ValueError(f"{sweep}: re-key sweep must have one parent")
                    rekey_cache[sweep] = rekey_transitions(
                        root,
                        tools,
                        language,
                        sweep_parents[0],
                        sweep,
                    )
                allowed = apply_transitions(allowed, rekey_cache[sweep], current)
            if grew(current, allowed):
                raise ValueError(
                    f"{filename}: committed baseline grew relative to an earlier version"
                )


def merge_allowances(root, tools, language, filename):
    if not git(root, "ls-files", "--unmerged", "-z", "--", filename):
        return None, None
    # Both sides must still allow a finding. Project across any listed sweeps
    # since the merge base so a formatting sweep can merge with a lint fix.
    ours = baseline(git(root, "show", f":2:{filename}").decode())
    theirs = baseline(git(root, "show", f":3:{filename}").decode())
    merge_head = subprocess.run(
        ["/usr/bin/git", "rev-parse", "--verify", "--quiet", "MERGE_HEAD^{commit}"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if merge_head.returncode == 0:
        other = merge_head.stdout.strip()
        head = git(root, "rev-parse", "HEAD").decode().strip()
        base = git(root, "merge-base", head, other).decode().strip()
        for source_rev, target_map, peer_map in (
            (head, theirs, ours),
            (other, ours, theirs),
        ):
            ignored = ignore_revs(root, source_rev)
            for sweep in topo_sweeps_between(root, base, source_rev, ignored):
                sweep_parents = commit_parents(root, sweep)
                if len(sweep_parents) != 1:
                    raise ValueError(f"{sweep}: re-key sweep must have one parent")
                transitions = rekey_transitions(
                    root,
                    tools,
                    language,
                    sweep_parents[0],
                    sweep,
                )
                projected = apply_transitions(target_map, transitions, peer_map)
                if target_map is theirs:
                    theirs = projected
                else:
                    ours = projected
    return ours & theirs, ours


def render(entries):
    return HEADER + "".join(
        "\t".join((*key, str(count))) + "\n" for key, count in sorted(entries.items())
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--language", required=True, choices=CONFIG)
    parser.add_argument("--tools-prefix")
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--initialize",
        action="store_true",
        help="print initial baseline to stdout when the baseline is absent",
    )
    output.add_argument(
        "--refresh", action="store_true", help="atomically remove stale allowances in place"
    )
    output.add_argument(
        "--rekey",
        action="store_true",
        help="atomically re-key allowances changed only by formatting",
    )
    parser.add_argument(
        "--pending-sweep",
        action="append",
        default=[],
        help="with --rekey, treat an earlier sweep commit as pending ignore",
    )
    args = parser.parse_args()
    if args.pending_sweep and not args.rekey:
        parser.error("--pending-sweep requires --rekey")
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
    rekey_count = 0
    dropped_count = 0
    if args.initialize:
        verify_history_complete(root, filename)
        if (
            (root / filename).exists()
            or (root / filename).is_symlink()
            or baseline_commits(root, filename)
        ):
            raise ValueError(f"{filename}: baseline already exists")
        allowances = Counter()
    else:
        original = POLICY["regular_path"](root, filename).read_bytes()
        allowances, merge_cap = merge_allowances(root, tools, args.language, filename)
        merging = allowances is not None
        if merging and not args.refresh:
            raise ValueError(f"{filename}: baseline merge conflict. Refresh with: {refresh}")
        if not merging:
            allowances = baseline(original.decode())
        pending = {FORMAT["revision"](root, rev).lower() for rev in args.pending_sweep}
        verify_shrinkage(
            root, tools, args.language, filename, allowances, merge_cap, extra_ignored=pending
        )
        if args.rekey:
            if args.language not in FORMAT["LANGUAGES"]:
                raise ValueError(f"{args.language}: re-key requires a pinned formatter")
            head_entry = git(root, "ls-tree", "-z", "HEAD", "--", filename)
            if not head_entry:
                raise ValueError(f"{filename}: re-key requires a committed baseline")
            tracked = baseline_blob(root, head_entry.split(b"\t", 1)[0].split()[2].decode())
            if allowances != tracked:
                raise ValueError(f"{filename}: working baseline differs from HEAD")
            transitions = rekey_transitions(root, tools, args.language, "HEAD", None)
            allowances = apply_transitions(tracked, transitions, Counter())
            rekey_count = sum(sum(new_fps.values()) for _, new_fps in transitions)
            dropped_count = sum(
                sum(old_fps.values()) - sum(new_fps.values()) for old_fps, new_fps in transitions
            )
    size, current, locations = collect(selection, tools, args.language)
    new = current - allowances
    stale = allowances - current
    if args.initialize:
        print(render(current), end="")
        return 0
    if args.rekey and not new and not stale:
        updated = render(allowances).encode()
        if updated != original:
            FORMAT["replace_source"](root, filename, original, updated)
        suffix = f", dropped {dropped_count}" if dropped_count else ""
        print(f"{filename}: re-keyed {rekey_count} allowances{suffix}")
        return 0
    if args.refresh and not new:
        updated = render(current).encode()
        if updated != original:
            FORMAT["replace_source"](root, filename, original, updated)
        print(
            f"{filename}: refreshed {sum(stale.values())} stale allowances"
            + (" and resolved baseline contents" if merging else "")
        )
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
    print(
        f"{args.language}: checked {size} files, {sum(current.values())} findings, "
        f"{sum(new.values())} new, {sum(stale.values())} stale"
    )
    return int(bool(new or stale))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        sys.exit(f"check-lint: {error}")
