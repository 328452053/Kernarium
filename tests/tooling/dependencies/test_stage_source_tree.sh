#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
#
# stage_source_tree stages the verified tree of a repository and nothing of
# its working directory: an edit that Git status does not report (an
# assumed-unchanged file, an ignored one, or an edit after verification)
# never reaches what a builder compiles.
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
TEST_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/uml-stage-source-tree.XXXXXX")
trap 'rm -rf -- "$TEST_ROOT"' EXIT HUP INT TERM

TEST_NAME=test-stage-source-tree.sh
. "$(dirname -- "$0")/../support/expect.sh"
. "$ROOT_DIR/dependencies/build-common.sh"

REPOSITORY="$TEST_ROOT/repository"
git init -q "$REPOSITORY"
git -C "$REPOSITORY" config user.name fixture
git -C "$REPOSITORY" config user.email fixture@example.invalid
mkdir -p "$REPOSITORY/External/lib" "$REPOSITORY/docs"
printf '%s\n' 'committed library' >"$REPOSITORY/External/lib/source.c"
printf '%s\n' 'committed notes' >"$REPOSITORY/docs/notes.txt"
printf '%s\n' 'docs/ export-ignore' >"$REPOSITORY/.gitattributes"
git -C "$REPOSITORY" add -A
git -C "$REPOSITORY" commit -q -m fixture
TREE=$(git -C "$REPOSITORY" rev-parse 'HEAD^{tree}')

# Every edit below is one a clean-status verification does not see or that
# follows it.
git -C "$REPOSITORY" update-index --skip-worktree External/lib/source.c
printf '%s\n' 'edited after verification' >"$REPOSITORY/External/lib/source.c"
printf '%s\n' 'ignored extra file' >"$REPOSITORY/External/lib/extra.c"
printf '%s\n' extra.c >>"$REPOSITORY/.git/info/exclude"
[ -z "$(git -C "$REPOSITORY" status --porcelain)" ] ||
	fail "the fixture edits are visible to Git status"

DESTINATION="$TEST_ROOT/staged"
mkdir "$DESTINATION"
stage_source_tree "$REPOSITORY" "$DESTINATION" "$TREE"
[ "$(cat "$DESTINATION/External/lib/source.c")" = 'committed library' ] ||
	fail "the staged source is the working directory's, not the verified tree's"
[ ! -e "$DESTINATION/External/lib/extra.c" ] ||
	fail "an ignored working file reached the staged tree"
[ -f "$DESTINATION/docs/notes.txt" ] ||
	fail "an export-ignore attribute removed a committed file"
[ ! -e "$DESTINATION/.git" ] || fail "the staged tree carries Git state"
[ -f "$DESTINATION/.gitattributes" ] ||
	fail "the staged tree lost a committed file"

# A repository that has moved off the verified tree is refused.
git -C "$REPOSITORY" update-index --no-skip-worktree External/lib/source.c
git -C "$REPOSITORY" add External/lib/source.c
git -C "$REPOSITORY" commit -q -m moved
MOVED="$TEST_ROOT/moved"
mkdir "$MOVED"
(stage_source_tree "$REPOSITORY" "$MOVED" "$TREE") >/dev/null 2>&1 &&
	fail "a repository at another tree than the verified one was staged"
[ -z "$(ls -A "$MOVED")" ] || fail "a refused staging wrote files"

# The x86 builder stages what its series verified, by this one function.
grep -q 'stage_source_tree "\$SOURCE_ROOT/fex" "\$FEX_SOURCE" "\$FEX_TREE"' \
	"$ROOT_DIR/dependencies/build-ios-x86.sh" ||
	fail "build-ios-x86.sh does not stage its FEX source from the verified tree"
if grep -q 'rsync' "$ROOT_DIR/dependencies/build-ios-x86.sh"; then
	fail "build-ios-x86.sh copies a working directory"
fi

printf '%s\n' "stage_source_tree tests passed"
