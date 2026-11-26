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
PYTHON=python3
. "$ROOT_DIR/dependencies/build-common.sh"

REPOSITORY="$TEST_ROOT/repository"
git init -q "$REPOSITORY"
mkdir -p "$REPOSITORY/External/lib" "$REPOSITORY/docs"
printf '%s\n' 'committed library' >"$REPOSITORY/External/lib/source.c"
printf '%s\n' 'committed notes' >"$REPOSITORY/docs/notes.txt"
printf '%s\n' 'committed $Id$ line' >"$REPOSITORY/docs/ident.txt"
# A file with CR LF line ends and a byte no text encoding keeps, an executable
# file and a symbolic link: the bytes, modes and link targets that stage.
printf 'line one\r\nline two\r\n\377\000end\r\n' >"$REPOSITORY/docs/binary.dat"
printf '%s\n' '#!/bin/sh' >"$REPOSITORY/External/lib/run.sh"
chmod 755 "$REPOSITORY/External/lib/run.sh"
ln -s source.c "$REPOSITORY/External/lib/link.c"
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

# Attributes and configuration of the live checkout, which Git applies when it
# checks a tree out: an encoding, an end-of-line conversion, an ident
# expansion and a smudge filter. None of them changes a committed byte.
cat >"$REPOSITORY/.git/info/attributes" <<'ATTRIBUTES'
External/lib/source.c working-tree-encoding=UTF-16 eol=crlf
docs/ident.txt ident
docs/notes.txt filter=mangle
docs/binary.dat text eol=lf
ATTRIBUTES
GIT_CONFIG_COUNT=2
GIT_CONFIG_KEY_0=core.autocrlf
GIT_CONFIG_VALUE_0=true
GIT_CONFIG_KEY_1=filter.mangle.smudge
GIT_CONFIG_VALUE_1='tr a-z A-Z'
export GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0 \
	GIT_CONFIG_KEY_1 GIT_CONFIG_VALUE_1

DESTINATION="$TEST_ROOT/staged"
mkdir "$DESTINATION"
stage_source_tree "$REPOSITORY" "$DESTINATION" "$TREE"
# Every committed entry is staged as committed: its blob's bytes, its mode, its
# link target.
git -C "$REPOSITORY" ls-tree -r "$TREE" | while read -r mode type object path; do
	case $mode in
	120000) [ "$(readlink "$DESTINATION/$path")" = \
		"$(git -C "$REPOSITORY" cat-file blob "$object")" ] ||
		fail "the link $path was not staged as committed" ;;
	*)
		git -C "$REPOSITORY" cat-file blob "$object" |
			cmp -s - "$DESTINATION/$path" ||
			fail "$path was not staged with its committed bytes"
		if [ "$mode" = 100755 ]; then
			[ -x "$DESTINATION/$path" ] || fail "$path lost its mode"
		else
			[ ! -x "$DESTINATION/$path" ] || fail "$path gained a mode"
		fi
		;;
	esac
done
[ "$(cat "$DESTINATION/External/lib/source.c")" = 'committed library' ] ||
	fail "the staged source is the working directory's, not the verified tree's"
[ ! -e "$DESTINATION/External/lib/extra.c" ] ||
	fail "an ignored working file reached the staged tree"
[ -f "$DESTINATION/docs/notes.txt" ] ||
	fail "an export-ignore attribute removed a committed file"
[ ! -e "$DESTINATION/.git" ] || fail "the staged tree carries Git state"
[ -f "$DESTINATION/.gitattributes" ] ||
	fail "the staged tree lost a committed file"

unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0 \
	GIT_CONFIG_KEY_1 GIT_CONFIG_VALUE_1
rm -f -- "$REPOSITORY/.git/info/attributes"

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
