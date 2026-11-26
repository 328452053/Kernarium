#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build the x86-64 guest Vulkan runtime inside the prepared builder root, from
# the fetched, pinned sources, and publish it with its receipt.
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repository=$(CDPATH= cd -- "$here/../../.." && pwd)
fail()
{
	printf '%s\n' "tools/rootfs/steam-x86_64/build-graphics.sh: $*" >&2
	exit 1
}
usage()
{
	printf '%s\n' 'Usage: build-graphics.sh --inputs PATH --work ABSENT_PATH --output ABSENT_PATH'
}
. "$here/../producer.sh"
inputs= work_dir= output=
while [ "$#" -gt 0 ]; do
	case "$1" in
	--inputs) inputs=$2; shift 2 ;;
	--work) work_dir=$2; shift 2 ;;
	--output) output=$2; shift 2 ;;
	-h|--help) usage; exit 0 ;;
	*) usage >&2; exit 2 ;;
	esac
done
case "$inputs:$work_dir:$output" in /*:/*:/*) ;; *) usage >&2; exit 2 ;; esac
producer_require_host x86_64 unshare zstd
producer_require_absent "work path" "$work_dir"
producer_require_absent output "$output"
inputs=$(realpath "$inputs")
python3 -B "$here/prepare-inputs.py" --root "$inputs" --verify
mkdir -p "$work_dir" "$(dirname "$output")"
work_dir=$(realpath "$work_dir")
builder=$work_dir/builder
mkdir -p "$builder"
sudo -n tar --zstd -xf "$inputs/builder.tar.zst" -C "$builder"
# The closure root is a writable copy of the base root the image is made from.
sudo -n mkdir -p "$builder/graphics/closure" "$builder/graphics/in" "$builder/opt/uml"
sudo -n tar --zstd -xf "$inputs/base.tar.zst" -C "$builder/graphics/closure"
sudo -n cp -a "$inputs/graphics-sources/." "$builder/graphics/in/"
sudo -n chown -R 0:0 "$builder/graphics/in"
# The sealer's verifiers read the producer's own metadata and the series it
# is built against, so the builder holds a copy of exactly those paths.
(CDPATH= cd -- "$repository" && tar -cf - tools/rootfs/vulkan scripts/patch_series.py \
	tests/integration/gpu/opengl_cts_plan.py dependencies/patches/mesa \
	dependencies/patches/virglrenderer) | sudo -n tar -xf - -C "$builder/opt/uml"
"$here/run-in-root.sh" "$builder" python3 -B /opt/uml/tools/rootfs/vulkan/build-runtime.py \
	--architecture amd64 --sources /graphics/in --work-root /graphics/work \
	--metadata-root /opt/uml/tools/rootfs/vulkan --outer-root /opt/uml \
	--closure-root /graphics/closure --runtime-root /graphics/runtime \
	--receipt /graphics/runtime.receipt.json
producer_stage "$(dirname "$output")" "$(basename "$output")"
stage=$staging_dir
sudo -n cp -a "$builder/graphics/runtime" "$stage/runtime"
sudo -n cp "$builder/graphics/runtime.receipt.json" "$stage/runtime.receipt.json"
sudo -n chown -R "$(id -u):$(id -g)" "$stage"
chmod -R u+rwX "$stage"
producer_publish "$stage" "$output"
producer_finish
sudo -n rm -rf -- "$builder"
printf '%s\n' "Built the x86-64 guest graphics runtime: $output"
