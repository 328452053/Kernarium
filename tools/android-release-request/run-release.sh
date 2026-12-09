#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Coordinator entry point. Start detached with stdin closed.
set -euo pipefail
verify_kit() {
    python3 -I -B - "$1" "$2" <<'VERIFY_KIT'
import hashlib, os, re, stat, sys
from pathlib import Path

root = Path(sys.argv[1]).resolve(strict=True)
manifest = root / "SHA256SUMS"
def readonly(path, kind):
    mode = path.lstat().st_mode
    if not kind(mode) or mode & 0o222:
        raise SystemExit("request must be sealed and read-only")
readonly(root, stat.S_ISDIR)
readonly(manifest, stat.S_ISREG)
raw = manifest.read_bytes()
if not re.fullmatch(r"[0-9a-f]{64}", sys.argv[2]) or hashlib.sha256(raw).hexdigest() != sys.argv[2]:
    raise SystemExit("request manifest does not match the supplied seal")
members = {}
for line in raw.decode("ascii").splitlines():
    match = re.fullmatch(r"([0-9a-f]{64})  \./([A-Za-z0-9_./-]+)", line)
    if not match:
        raise SystemExit("unsafe request manifest member")
    digest, name = match.groups()
    if name == "SHA256SUMS" or any(part in ("", ".", "..") for part in name.split("/")) or name in members:
        raise SystemExit("unsafe or repeated request manifest member")
    members[name] = digest
actual = set()
for here, dirs, files in os.walk(root, followlinks=False):
    for directory in dirs:
        readonly(Path(here) / directory, stat.S_ISDIR)
    for filename in files:
        path = Path(here) / filename
        readonly(path, stat.S_ISREG)
        if path != manifest:
            actual.add(path.relative_to(root).as_posix())
if actual != members.keys():
    raise SystemExit("request manifest membership mismatch")
for name, digest in members.items():
    with (root / name).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise SystemExit(f"sealed request member differs: {name}")
print("PASS trusted read-only request and supplied seal")
VERIFY_KIT
}
umask 077
unset BASH_ENV ENV
CDPATH= cd -- "$(dirname "$0")"
root=$(pwd -P)
case "${1:-}" in
    start)
        if [ "${2:-}" = --verify ]; then seal=${6:?}; else seal=${4:?}; fi ;;
    abort|hand) seal=${4:?} ;;
    status) if [ "$#" -ge 6 ]; then seal=${4:?}; else seal=; fi ;;
    *) echo "usage: run-release.sh start|status|abort|hand ..." >&2; exit 64 ;;
esac
if [ -n "$seal" ]; then verify_kit "$root" "$seal"; fi
exec python3 -I -B "$root/host/driver.py" "$@"
