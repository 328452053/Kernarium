#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Network preparation of the Debian roots, called by prepare-inputs.py only.
# The base root is what the image ships; the builder root is that root plus
# the development packages the splash renderer, the VA-API backend and the
# guest graphics runtime build against.
set -euo pipefail
inputs=$1
policy=$2
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
base=$inputs/base-root
builder=$inputs/builder-root
# A prepared pair is reused only for the policy that made it, so a changed
# package list or snapshot is never silently kept.
if [ -f "$inputs/base.tar.zst" ] && [ -f "$inputs/builder.tar.zst" ]; then
	test "$(cat "$inputs/.roots-policy" 2>/dev/null)" = "$policy" || {
		printf '%s\n' 'prepare-base.sh: the prepared roots belong to another lock; remove them first' >&2
		exit 1
	}
	exit 0
fi
sudo -n rm -rf -- "$base" "$builder"
include=$(paste -sd, "$inputs/base.list")
mapfile -t sources < "$inputs/debian-sources.list"
# mmdebstrap installs the base set and Essential in one apt run; gamescope
# comes from trixie-backports, which the source lines carry as not automatic.
sudo -n mmdebstrap --mode=root --variant=minbase --architectures=amd64 \
	--include="$include" \
	--customize-hook='chroot "$1" env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends -t trixie-backports gamescope' \
	trixie "$base" "${sources[@]}"
test -z "$(sudo -n chroot "$base" dpkg --audit)"
test -z "$(sudo -n chroot "$base" dpkg --print-foreign-architectures)"
sudo -n chroot "$base" dpkg-query -W -f='${binary:Package}\t${Version}\n' | sort > "$inputs/base.packages.tsv"
sudo -n tar --zstd -cf "$inputs/base.tar.zst.partial" -C "$base" .
sudo -n chown "$(id -u):$(id -g)" "$inputs/base.tar.zst.partial"
mv "$inputs/base.tar.zst.partial" "$inputs/base.tar.zst"
# The builder is the runtime closure plus its development packages. It never
# becomes part of the image.
sudo -n mkdir "$builder"
sudo -n tar --zstd -xf "$inputs/base.tar.zst" -C "$builder"
sudo -n cp -L /etc/resolv.conf "$builder/etc/resolv.conf"
sudo -n tee "$builder/usr/sbin/policy-rc.d" >/dev/null <<'POLICY'
#!/bin/sh
exit 101
POLICY
sudo -n chmod +x "$builder/usr/sbin/policy-rc.d"
"$here/run-in-root.sh" "$builder" env DEBIAN_FRONTEND=noninteractive apt-get update
"$here/run-in-root.sh" "$builder" env DEBIAN_FRONTEND=noninteractive \
	apt-get install -y --no-install-recommends $(cat "$inputs/builder.list")
test -z "$(sudo -n chroot "$builder" dpkg --audit)"
sudo -n chroot "$builder" dpkg-query -W -f='${binary:Package}\t${Version}\n' | sort > "$inputs/builder.packages.tsv"
sudo -n chroot "$builder" apt-get clean
sudo -n rm -f "$builder/usr/sbin/policy-rc.d"
sudo -n tar --zstd -cf "$inputs/builder.tar.zst.partial" -C "$builder" .
sudo -n chown "$(id -u):$(id -g)" "$inputs/builder.tar.zst.partial"
mv "$inputs/builder.tar.zst.partial" "$inputs/builder.tar.zst"
printf '%s\n' "$policy" > "$inputs/.roots-policy"
sudo -n rm -rf -- "$base" "$builder"
