#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Run COMMAND chrooted into a Debian ROOT as root, in private mount and PID
# namespaces with /proc and /dev, so nothing it mounts outlives the command.
# Usage: run-in-root.sh ROOT [--bind-source SOURCE] COMMAND [ARG...]
set -euo pipefail
if [ "$#" -lt 2 ]; then
	printf '%s\n' 'Usage: run-in-root.sh ROOT [--bind-source SOURCE] COMMAND [ARG...]' >&2
	exit 2
fi
root=$(realpath -- "$1")
shift
source=
if [ "$1" = --bind-source ]; then
	[ "$#" -ge 3 ] || exit 2
	source=$(realpath -- "$2")
	[ -d "$source" ] && [ -d "$root/mnt" ] || exit 2
	shift 2
fi
[ -d "$root/proc" ] && [ -d "$root/dev" ] || {
	printf '%s\n' "run-in-root.sh: not a root: $root" >&2
	exit 2
}
exec sudo -n unshare --mount --pid --fork --mount-proc="$root/proc" -- \
	sh -eu -c '
		root=$1 source=$2
		shift 2
		mount --rbind /dev "$root/dev"
		mount --make-rslave "$root/dev"
		if [ -n "$source" ]; then
			mount --bind "$source" "$root/mnt"
			mount -o remount,bind,ro "$root/mnt"
		fi
		exec chroot "$root" "$@"
	' sh "$root" "$source" "$@"
