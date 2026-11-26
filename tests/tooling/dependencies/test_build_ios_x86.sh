#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
#
# build-ios-x86.sh builds the verified tree of the prepared FEX source in a
# private environment: an edit Git status does not report, and a caller's
# compiler, flags and search paths, change nothing. Skips (77) where the FEX
# source is not prepared or the Simulator SDK is absent.
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
SOURCES="${UML_DEPENDENCY_SOURCE_ROOT:-$ROOT_DIR/external/sources}"
TEST_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/uml-ios-x86-builder.XXXXXX")
trap 'rm -rf -- "$TEST_ROOT"' EXIT HUP INT TERM

TEST_NAME=test-build-ios-x86.sh
. "$(dirname -- "$0")/../support/expect.sh"

skip()
{
	printf '%s\n' "$TEST_NAME: skipped: $*"
	exit 77
}

[ -d "$SOURCES/fex/.git" ] || [ -f "$SOURCES/fex/.git" ] ||
	skip "the FEX source is not prepared"
xcrun --sdk iphonesimulator --show-sdk-path >/dev/null 2>&1 ||
	skip "no iOS Simulator SDK"
"$ROOT_DIR/dependencies/prepare.sh" --product ios-x86 --root "$SOURCES" \
	--verify >/dev/null 2>&1 || skip "the FEX source does not verify"

# A copy of the prepared sources, whose cephes build file carries an edit that
# Git status cannot see and that fails the build if it is read.
COPY="$TEST_ROOT/sources"
cp -R "$SOURCES" "$COPY"
git -C "$COPY/fex" update-index --skip-worktree External/cephes/CMakeLists.txt
printf '\n%s\n' 'message(FATAL_ERROR "the working directory was built")' \
	>>"$COPY/fex/External/cephes/CMakeLists.txt"
[ -z "$(git -C "$COPY/fex" status --porcelain)" ] ||
	fail "the fixture edit is visible to Git status"

# The caller's environment would break the build if it reached it.
PREFIX="$TEST_ROOT/prefix/x86"
env CC=/usr/bin/false CXX=/usr/bin/false CFLAGS=-DFROM_THE_CALLER \
	CXXFLAGS=-DFROM_THE_CALLER LDFLAGS=-lfrom_the_caller \
	CMAKE_PREFIX_PATH="$TEST_ROOT/nowhere" \
	"$ROOT_DIR/dependencies/build-ios-x86.sh" --platform ios-simulator \
	--source-root "$COPY" --prefix "$PREFIX" --work-root "$TEST_ROOT/work" \
	>"$TEST_ROOT/build.out" 2>&1 ||
	{ cat "$TEST_ROOT/build.out" >&2; fail "the build did not ignore its caller's environment and the unseen edit"; }
"$ROOT_DIR/dependencies/build-ios-x86.sh" --platform ios-simulator \
	--prefix "$PREFIX" --verify-only >/dev/null ||
	fail "the built prefix does not verify"
grep -q "$(git -C "$COPY/fex" rev-parse 'HEAD^{tree}')" \
	"$PREFIX/share/uml-dependencies/source-trees.tsv" ||
	fail "the receipt does not record the verified tree"

printf '%s\n' "iOS x86 builder tests passed"
