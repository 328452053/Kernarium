#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Build and verify an offline private prefix of pinned arm64 macOS
# formatting and linting tools from archives authenticated by
# dependencies/prepare.sh --archive-manifest.
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CACHE_ROOT=${UML_DEPENDENCY_CACHE:-"$ROOT_DIR/.build/dependency-cache"}
PREFIX=${UML_LINT_TOOLS_PREFIX:-"$ROOT_DIR/.build/dependencies/lint-tools-arm64"}
WORK_ROOT=${UML_LINT_TOOLS_BUILD_ROOT:-"$ROOT_DIR/.build/work/lint-tools"}
LINT_MANIFEST="$ROOT_DIR/dependencies/lint-tools/archives.tsv"
LLVM_MANIFEST="$ROOT_DIR/dependencies/llvm/archives.tsv"
VERIFY_SCRIPT="$ROOT_DIR/dependencies/cmake/VerifyLintToolsPrefix.cmake"
JOBS=8
DEPLOYMENT_TARGET=27.0
VERIFY_ONLY=0

fail()
{
	printf '%s\n' "dependencies/build-lint-tools.sh: $*" >&2
	exit 1
}

usage()
{
	cat <<'EOF'
Usage: dependencies/build-lint-tools.sh [options]

Options:
  --cache PATH      Archive cache (default: .build/dependency-cache)
  --prefix PATH     Output prefix (default: ${UML_LINT_TOOLS_PREFIX:-.build/dependencies/lint-tools-arm64})
  --work-root PATH  Temporary LLVM build parent (default: .build/work/lint-tools)
  --jobs N          Parallel LLVM build jobs (default: 8)
  --verify-only     Verify an existing prefix without modifying anything
  -h, --help        Show this help

Prepare the authenticated archives first:
  dependencies/prepare.sh --archive-manifest dependencies/lint-tools/archives.tsv
  dependencies/prepare.sh --archive-manifest dependencies/llvm/archives.tsv
EOF
}

while [ "$#" -gt 0 ]; do
	case "$1" in
	--cache)
		[ "$#" -ge 2 ] || fail "--cache requires a path"
		CACHE_ROOT=$2
		shift 2
		;;
	--prefix)
		[ "$#" -ge 2 ] || fail "--prefix requires a path"
		PREFIX=$2
		shift 2
		;;
	--work-root)
		[ "$#" -ge 2 ] || fail "--work-root requires a path"
		WORK_ROOT=$2
		shift 2
		;;
	--jobs)
		[ "$#" -ge 2 ] || fail "--jobs requires a positive integer"
		JOBS=$2
		shift 2
		;;
	--verify-only)
		VERIFY_ONLY=1
		shift
		;;
	-h|--help)
		usage
		exit 0
		;;
	*) fail "unknown option: $1" ;;
	esac
done

case "$JOBS" in
''|*[!0-9]*) fail "jobs must be a positive integer" ;;
esac
[ "$JOBS" -gt 0 ] || fail "jobs must be a positive integer"
[ "$(uname -s)" = Darwin ] || fail "lint-tools requires macOS"
case "$(uname -m)" in
arm64|aarch64) ;;
*) fail "lint-tools requires an arm64 host" ;;
esac
[ -r "$LINT_MANIFEST" ] || fail "missing lint-tools manifest: $LINT_MANIFEST"
[ -r "$LLVM_MANIFEST" ] || fail "missing LLVM manifest: $LLVM_MANIFEST"
[ -r "$VERIFY_SCRIPT" ] || fail "missing verifier script: $VERIFY_SCRIPT"

. "$ROOT_DIR/dependencies/build-common.sh"

find_tool CMAKE cmake
find_tool XCRUN xcrun
LIPO=$("$XCRUN" --find lipo)
[ -x "$LIPO" ] || fail "xcrun returned an invalid lipo tool"

sha256_file()
{
	shasum -a 256 "$1" | awk '{print $1}'
}

manifest_entry()
{
	awk -F '\t' -v pat="$2" '
		/^#/ || /^[[:space:]]*$/ || $1 == "name" { next }
		$1 ~ pat { print $1 "\t" $3; found = 1; exit }
		END { if (!found) exit 1 }
	' "$1"
}

tool_expected_version()
{
	case "$1" in
	clang-format)
		name=$(manifest_entry "$LLVM_MANIFEST" '^llvm-project-.*\.src\.tar\.xz$' |
			awk -F '\t' '{print $1}') || fail "llvm archive missing from $LLVM_MANIFEST"
		ver=${name#llvm-project-}
		printf '%s\n' "${ver%.src.tar.xz}"
		;;
	ruff)
		name=$(manifest_entry "$LINT_MANIFEST" '^ruff-.*-aarch64-apple-darwin\.tar\.gz$' |
			awk -F '\t' '{print $1}') || fail "ruff archive missing from $LINT_MANIFEST"
		ver=${name#ruff-}
		printf '%s\n' "${ver%-aarch64-apple-darwin.tar.gz}"
		;;
	gersemi)
		name=$(manifest_entry "$LINT_MANIFEST" '^gersemi-.*-macos-arm$' |
			awk -F '\t' '{print $1}') || fail "gersemi archive missing from $LINT_MANIFEST"
		ver=${name#gersemi-}
		printf '%s\n' "${ver%-macos-arm}"
		;;
	shfmt)
		name=$(manifest_entry "$LINT_MANIFEST" '^shfmt-.*-darwin-arm64$' |
			awk -F '\t' '{print $1}') || fail "shfmt archive missing from $LINT_MANIFEST"
		ver=${name#shfmt-}
		printf '%s\n' "${ver%-darwin-arm64}"
		;;
	shellcheck)
		name=$(manifest_entry "$LINT_MANIFEST" '^shellcheck-.*\.darwin\.aarch64\.tar\.xz$' |
			awk -F '\t' '{print $1}') || fail "shellcheck archive missing from $LINT_MANIFEST"
		ver=${name#shellcheck-v}
		printf '%s\n' "${ver%.darwin.aarch64.tar.xz}"
		;;
	swiftlint)
		name=$(manifest_entry "$LINT_MANIFEST" '^swiftlint-.*-macos\.zip$' |
			awk -F '\t' '{print $1}') || fail "swiftlint archive missing from $LINT_MANIFEST"
		ver=${name#swiftlint-}
		printf '%s\n' "${ver%-macos.zip}"
		;;
	rumdl)
		name=$(manifest_entry "$LINT_MANIFEST" '^rumdl-.*-aarch64-apple-darwin\.tar\.gz$' |
			awk -F '\t' '{print $1}') || fail "rumdl archive missing from $LINT_MANIFEST"
		ver=${name#rumdl-v}
		printf '%s\n' "${ver%-aarch64-apple-darwin.tar.gz}"
		;;
	*) fail "unknown lint tool: $1" ;;
	esac
}

tool_receipt_key()
{
	case "$1" in
	clang-format) printf '%s\n' CLANG_FORMAT ;;
	ruff) printf '%s\n' RUFF ;;
	gersemi) printf '%s\n' GERSEMI ;;
	shfmt) printf '%s\n' SHFMT ;;
	shellcheck) printf '%s\n' SHELLCHECK ;;
	swiftlint) printf '%s\n' SWIFTLINT ;;
	rumdl) printf '%s\n' RUMDL ;;
	*) fail "unknown lint tool: $1" ;;
	esac
}

verify_arm64_binary()
{
	archs=$("$LIPO" -archs "$1" 2>/dev/null || true)
	case " $archs " in
	*" arm64 "*) ;;
	*) fail "binary does not include arm64 architecture ($archs): $1" ;;
	esac
}

capture_tool_version()
{
	tool=$1
	bin=$2
	expected_ver=$3
	case "$tool" in
	swiftlint) flag=version ;;
	*) flag=--version ;;
	esac
	if ! raw=$("$bin" "$flag"); then
		fail "$bin $flag failed"
	fi
	line=$(printf '%s\n' "$raw" | awk -v ver="$expected_ver" '
		index($0, ver) > 0 { print; found = 1; exit }
		END { if (!found) exit 1 }
	') || fail "$bin $flag output did not report pinned version $expected_ver: $raw"
	case "$line" in
	*\'*) fail "$bin $flag output contains unsupported single quote: $line" ;;
	esac
	printf '%s\n' "$line"
}

read_receipt_value()
{
	awk -v key="$2" '
		BEGIN { found = 0 }
		index($0, key "=") == 1 {
			val = substr($0, length(key) + 2)
			if (val ~ /^'\''.*'\''$/) {
				val = substr(val, 2, length(val) - 2)
			}
			print val
			found = 1
			exit
		}
		END { if (!found) exit 1 }
	' "$1"
}

verify_prefix()
{
	target_prefix=$1
	[ ! -L "$target_prefix" ] ||
		fail "prefix must not be a symbolic link: $target_prefix"
	[ -d "$target_prefix" ] ||
		fail "prefix does not exist: $target_prefix"
	"$CMAKE" \
		-DPREFIX="$target_prefix" \
		-DMANIFEST="$LINT_MANIFEST" \
		-DLLVM_MANIFEST="$LLVM_MANIFEST" \
		-P "$VERIFY_SCRIPT" ||
		fail "lint-tools prefix verification failed: $target_prefix"

	receipt="$target_prefix/receipt.env"
	for tool in clang-format ruff gersemi shfmt shellcheck swiftlint rumdl; do
		bin="$target_prefix/bin/$tool"
		[ -f "$bin" ] && [ ! -L "$bin" ] && [ -x "$bin" ] ||
			fail "tool executable is missing or invalid: $bin"
		verify_arm64_binary "$bin"
		key=$(tool_receipt_key "$tool")
		expected_sha=$(read_receipt_value "$receipt" "TOOL_${key}_SHA256") ||
			fail "missing TOOL_${key}_SHA256 in $receipt"
		actual_sha=$(sha256_file "$bin")
		[ "$actual_sha" = "$expected_sha" ] ||
			fail "SHA-256 mismatch for $bin"
		expected_ver=$(tool_expected_version "$tool")
		recorded_line=$(read_receipt_value "$receipt" "TOOL_${key}_VERSION") ||
			fail "missing TOOL_${key}_VERSION in $receipt"
		actual_line=$(capture_tool_version "$tool" "$bin" "$expected_ver")
		[ "$actual_line" = "$recorded_line" ] ||
			fail "$bin version line '$actual_line' differs from receipt '$recorded_line'"
	done
}

if [ "$VERIFY_ONLY" -eq 1 ]; then
	[ -e "$PREFIX" ] || [ -L "$PREFIX" ] ||
		fail "prefix to verify does not exist: $PREFIX"
	[ ! -L "$PREFIX" ] ||
		fail "prefix must not be a symbolic link: $PREFIX"
	[ -d "$PREFIX" ] ||
		fail "prefix is not a directory: $PREFIX"
	PREFIX=$(CDPATH= cd -- "$PREFIX" && pwd -P)
	verify_prefix "$PREFIX"
	printf '%s\n' "verified lint tools prefix: $PREFIX"
	exit 0
fi

[ ! -e "$PREFIX" ] && [ ! -L "$PREFIX" ] ||
	fail "the output prefix already exists: $PREFIX"

find_tool NINJA ninja
find_tool PYTHON python3

"$ROOT_DIR/dependencies/prepare.sh" --validate-manifest-only \
	--archive-manifest "$LINT_MANIFEST" >/dev/null
"$ROOT_DIR/dependencies/prepare.sh" --validate-manifest-only \
	--archive-manifest "$LLVM_MANIFEST" >/dev/null

archive_hint="run:
  dependencies/prepare.sh --archive-manifest dependencies/lint-tools/archives.tsv
  dependencies/prepare.sh --archive-manifest dependencies/llvm/archives.tsv"

[ -d "$CACHE_ROOT/archives" ] ||
	fail "archive cache is absent: $CACHE_ROOT/archives; $archive_hint"
"$ROOT_DIR/dependencies/prepare.sh" --verify --cache "$CACHE_ROOT" \
	--archive-manifest "$LINT_MANIFEST" >/dev/null ||
	fail "lint-tools archive verification failed; $archive_hint"
"$ROOT_DIR/dependencies/prepare.sh" --verify --cache "$CACHE_ROOT" \
	--archive-manifest "$LLVM_MANIFEST" >/dev/null ||
	fail "LLVM archive verification failed; $archive_hint"

CACHE_ROOT=$(CDPATH= cd -- "$CACHE_ROOT" && pwd -P)

verify_cached_archive()
{
	manifest=$1
	pattern=$2
	row=$(manifest_entry "$manifest" "$pattern") ||
		fail "required archive matching $pattern is absent from $manifest"
	name=${row%%	*}
	expected_sha=${row#*	}
	archive_path="$CACHE_ROOT/archives/$expected_sha-$name"
	[ -f "$archive_path" ] ||
		fail "archive is missing: $archive_path; $archive_hint"
	actual_sha=$(sha256_file "$archive_path")
	[ "$actual_sha" = "$expected_sha" ] ||
		fail "archive SHA-256 mismatch for $archive_path; $archive_hint"
	printf '%s\n' "$archive_path"
}

RUFF_ARCHIVE=$(verify_cached_archive "$LINT_MANIFEST" '^ruff-.*-aarch64-apple-darwin\.tar\.gz$')
GERSEMI_ARCHIVE=$(verify_cached_archive "$LINT_MANIFEST" '^gersemi-.*-macos-arm$')
SHFMT_ARCHIVE=$(verify_cached_archive "$LINT_MANIFEST" '^shfmt-.*-darwin-arm64$')
SHELLCHECK_ARCHIVE=$(verify_cached_archive "$LINT_MANIFEST" '^shellcheck-.*\.darwin\.aarch64\.tar\.xz$')
SWIFTLINT_ARCHIVE=$(verify_cached_archive "$LINT_MANIFEST" '^swiftlint-.*-macos\.zip$')
RUMDL_ARCHIVE=$(verify_cached_archive "$LINT_MANIFEST" '^rumdl-.*-aarch64-apple-darwin\.tar\.gz$')
LLVM_ARCHIVE=$(verify_cached_archive "$LLVM_MANIFEST" '^llvm-project-.*\.src\.tar\.xz$')

PREFIX_PARENT=$(dirname -- "$PREFIX")
mkdir -p -- "$WORK_ROOT" "$PREFIX_PARENT"
WORK_ROOT=$(CDPATH= cd -- "$WORK_ROOT" && pwd -P)
PREFIX_PARENT=$(CDPATH= cd -- "$PREFIX_PARENT" && pwd -P)
PREFIX="$PREFIX_PARENT/$(basename -- "$PREFIX")"

TEMP_ROOT=$(mktemp -d "$WORK_ROOT/source-build.XXXXXX")
STAGE=$(mktemp -d "$PREFIX_PARENT/.lint-tools.XXXXXX")
LOG_DIR=$(mktemp -d "$WORK_ROOT/logs.XXXXXX")
cleanup()
{
	if [ -n "${TEMP_ROOT:-}" ] && [ -d "$TEMP_ROOT" ]; then
		"$CMAKE" -E remove_directory "$TEMP_ROOT"
	fi
	if [ -n "${STAGE:-}" ] && [ -d "$STAGE" ]; then
		"$CMAKE" -E remove_directory "$STAGE"
	fi
}
trap cleanup EXIT HUP INT TERM

mkdir -p -- "$STAGE/bin"

# Unpack and install the 6 prebuilt arm64 executables.
mkdir -p -- "$TEMP_ROOT/unpack/ruff"
/usr/bin/tar -xzf "$RUFF_ARCHIVE" -C "$TEMP_ROOT/unpack/ruff"
RUFF_BIN=$(find "$TEMP_ROOT/unpack/ruff" -type f -name ruff -print | head -n 1)
[ -f "$RUFF_BIN" ] || fail "ruff binary not found inside $RUFF_ARCHIVE"
install -m 0755 "$RUFF_BIN" "$STAGE/bin/ruff"

install -m 0755 "$GERSEMI_ARCHIVE" "$STAGE/bin/gersemi"
install -m 0755 "$SHFMT_ARCHIVE" "$STAGE/bin/shfmt"

mkdir -p -- "$TEMP_ROOT/unpack/shellcheck"
/usr/bin/tar -xJf "$SHELLCHECK_ARCHIVE" -C "$TEMP_ROOT/unpack/shellcheck"
SHELLCHECK_BIN=$(find "$TEMP_ROOT/unpack/shellcheck" -type f -name shellcheck -print | head -n 1)
[ -f "$SHELLCHECK_BIN" ] || fail "shellcheck binary not found inside $SHELLCHECK_ARCHIVE"
install -m 0755 "$SHELLCHECK_BIN" "$STAGE/bin/shellcheck"

mkdir -p -- "$TEMP_ROOT/unpack/swiftlint"
/usr/bin/unzip -q "$SWIFTLINT_ARCHIVE" -d "$TEMP_ROOT/unpack/swiftlint"
[ -f "$TEMP_ROOT/unpack/swiftlint/swiftlint" ] ||
	fail "swiftlint binary not found inside $SWIFTLINT_ARCHIVE"
install -m 0755 "$TEMP_ROOT/unpack/swiftlint/swiftlint" "$STAGE/bin/swiftlint"

mkdir -p -- "$TEMP_ROOT/unpack/rumdl"
/usr/bin/tar -xzf "$RUMDL_ARCHIVE" -C "$TEMP_ROOT/unpack/rumdl"
[ -f "$TEMP_ROOT/unpack/rumdl/rumdl" ] ||
	fail "rumdl binary not found inside $RUMDL_ARCHIVE"
install -m 0755 "$TEMP_ROOT/unpack/rumdl/rumdl" "$STAGE/bin/rumdl"

# Build clang-format from the pinned LLVM source archive offline under a clean environment.
TOP=$(basename -- "$LLVM_ARCHIVE")
case "$TOP" in
[0-9a-f]*-llvm-project-*) TOP=${TOP#*-} ;;
esac
TOP=${TOP%.tar.xz}
case "$TOP" in
llvm-project-*.src) ;;
*) fail "unexpected LLVM archive name: $(basename -- "$LLVM_ARCHIVE")" ;;
esac

NATIVE_SDK=$("$XCRUN" --sdk macosx --show-sdk-path)
[ -d "$NATIVE_SDK" ] || fail "xcrun returned an invalid macOS SDK"
CC=$("$XCRUN" --sdk macosx --find clang)
CXX=$("$XCRUN" --sdk macosx --find clang++)

LLVM_SOURCE="$TEMP_ROOT/llvm-source"
LLVM_BUILD="$TEMP_ROOT/llvm-build"
mkdir -p -- "$LLVM_SOURCE"
/usr/bin/tar -xJf "$LLVM_ARCHIVE" -C "$LLVM_SOURCE" --strip-components=1 \
	"$TOP/llvm" "$TOP/cmake" "$TOP/third-party" "$TOP/clang"
[ -f "$LLVM_SOURCE/llvm/CMakeLists.txt" ] && [ -f "$LLVM_SOURCE/clang/CMakeLists.txt" ] ||
	fail "LLVM archive holds no llvm/CMakeLists.txt or clang/CMakeLists.txt"

llvm_cmake()
{
	llvm_log="$LOG_DIR/llvm-$LLVM_STEP.log"
	if ! env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin TMPDIR="${TMPDIR:-/tmp}" \
		"$CMAKE" "$@" >"$llvm_log" 2>&1; then
		tail -n 40 "$llvm_log" >&2
		fail "LLVM $LLVM_STEP failed; the full log is $llvm_log"
	fi
}

LLVM_STEP=configure
llvm_cmake -S "$LLVM_SOURCE/llvm" -B "$LLVM_BUILD" \
	-G Ninja -DCMAKE_BUILD_TYPE=Release \
	-DCMAKE_MAKE_PROGRAM="$NINJA" -DCMAKE_ASM_COMPILER="$CC" \
	-DCMAKE_C_COMPILER="$CC" -DCMAKE_CXX_COMPILER="$CXX" \
	"-DCMAKE_IGNORE_PREFIX_PATH=/opt/homebrew;/usr/local" \
	-DCMAKE_FIND_USE_SYSTEM_ENVIRONMENT_PATH=OFF \
	-DCMAKE_OSX_ARCHITECTURES=arm64 \
	-DCMAKE_OSX_DEPLOYMENT_TARGET="$DEPLOYMENT_TARGET" \
	-DCMAKE_OSX_SYSROOT="$NATIVE_SDK" \
	-DLLVM_TARGETS_TO_BUILD= \
	-DLLVM_ENABLE_PROJECTS=clang -DLLVM_ENABLE_RUNTIMES= \
	-DLLVM_ENABLE_ZLIB=OFF -DLLVM_ENABLE_ZSTD=OFF -DLLVM_ENABLE_LIBXML2=OFF \
	-DLLVM_ENABLE_LIBEDIT=OFF -DLLVM_ENABLE_LIBPFM=OFF -DLLVM_ENABLE_FFI=OFF \
	-DLLVM_ENABLE_CURL=OFF -DLLVM_ENABLE_HTTPLIB=OFF \
	-DLLVM_ENABLE_BINDINGS=OFF -DLLVM_ENABLE_OCAMLDOC=OFF \
	-DLLVM_ENABLE_Z3_SOLVER=OFF \
	-DLLVM_INCLUDE_TESTS=OFF -DLLVM_INCLUDE_EXAMPLES=OFF \
	-DLLVM_INCLUDE_BENCHMARKS=OFF -DLLVM_INCLUDE_DOCS=OFF \
	-DBUILD_SHARED_LIBS=OFF

LLVM_STEP=build
llvm_cmake --build "$LLVM_BUILD" -j "$JOBS" --target clang-format

[ -f "$LLVM_BUILD/bin/clang-format" ] ||
	fail "LLVM build did not produce bin/clang-format"
install -m 0755 "$LLVM_BUILD/bin/clang-format" "$STAGE/bin/clang-format"

# Verify every installed binary and write receipt.env before publishing.
RECEIPT="$STAGE/receipt.env"
{
	printf 'LINT_TOOLS_RECEIPT_SCHEMA=1\n'
	printf 'LINT_TOOLS_MANIFEST_SHA256=%s\n' "$(sha256_file "$LINT_MANIFEST")"
	printf 'LLVM_MANIFEST_SHA256=%s\n' "$(sha256_file "$LLVM_MANIFEST")"
	for tool in clang-format ruff gersemi shfmt shellcheck swiftlint rumdl; do
		bin="$STAGE/bin/$tool"
		verify_arm64_binary "$bin"
		expected_ver=$(tool_expected_version "$tool")
		version_line=$(capture_tool_version "$tool" "$bin" "$expected_ver")
		key=$(tool_receipt_key "$tool")
		printf 'TOOL_%s_SHA256=%s\n' "$key" "$(sha256_file "$bin")"
		printf "TOOL_%s_VERSION='%s'\n" "$key" "$version_line"
	done
} >"$RECEIPT"

publish_verified "$STAGE" "$PREFIX" verify_prefix "lint tools prefix"
"$CMAKE" -E remove_directory "$LOG_DIR"
