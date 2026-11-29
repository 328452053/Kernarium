#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
VERIFIER="$ROOT_DIR/dependencies/cmake/VerifyIosX86Prefix.cmake"
TEST_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/uml-ios-x86-prefix.XXXXXX")
trap 'rm -rf -- "$TEST_ROOT"' EXIT HUP INT TERM

TEST_NAME=test-verify-ios-x86-prefix.sh
. "$(dirname -- "$0")/../support/expect.sh"

# Both platforms carry the first set; the device carries the second as well.
ARCHIVES="libsoftfloat_3e.a libcephes_128bit.a"
HEADERS="include/SoftFloat-3e/opts-GCC.h include/SoftFloat-3e/platform.h
include/SoftFloat-3e/primitiveTypes.h include/SoftFloat-3e/softfloat.h
include/SoftFloat-3e/softfloat_types.h include/cephes_128bit.h"
LICENSES="fex/LICENSE fex/cephes-LICENSE"
FEXCORE_ARCHIVES="libFEXCore.a libFEXCore_Base.a libJemallocDummy.a libfmt.a
libxxhash.a"
FEXCORE_HEADERS="include/FEXCore/Core/Context.h
include/FEXCore/Utils/AllocatorHooks.h include/FEXCore/Config/ConfigValues.inl
include/FEXCore/IR/IRDefines.inc include/fmt/format.h include/xxhash.h
include/ankerl/unordered_dense.h"
FEXCORE_LICENSES="fmt/LICENSE xxhash/LICENSE unordered-dense/LICENSE"

# FIXTURE_ROOT is a source root whose platform receipts bind the digest of the
# fixture's headers, in place of the pinned FEX headers' own. The real
# receipts' other rows, the manifest and the series are the checked-in ones.
FIXTURE_ROOT="$TEST_ROOT/source"
FIXTURE_DIGEST=$(printf '%s\n' fixture | shasum -a 256 | awk '{ print $1 }')
mkdir -p "$FIXTURE_ROOT/dependencies/platforms" \
	"$FIXTURE_ROOT/dependencies/patches/fex"
cp "$ROOT_DIR/dependencies/manifest.tsv" "$FIXTURE_ROOT/dependencies/"
cp "$ROOT_DIR/dependencies/patches/fex/series.tsv" \
	"$FIXTURE_ROOT/dependencies/patches/fex/"
for receipt in ios-device-x86-arm64.tsv ios-simulator-x86-arm64.tsv; do
	grep -v '^sha256:' "$ROOT_DIR/dependencies/platforms/$receipt" \
		>"$FIXTURE_ROOT/dependencies/platforms/$receipt"
	bound=$HEADERS
	[ "$receipt" = ios-device-x86-arm64.tsv ] &&
		bound="$HEADERS $FEXCORE_HEADERS"
	for header in $bound; do
		printf 'sha256:%s\t%s\n' "$header" "$FIXTURE_DIGEST" \
			>>"$FIXTURE_ROOT/dependencies/platforms/$receipt"
	done
done

verify()
{
	cmake -DPREFIX="$1" -DSOURCE_ROOT="${3:-$FIXTURE_ROOT}" -DPLATFORM="$2" \
		-P "$VERIFIER"
}

series_tree()
{
	awk -F '\t' '$1 == "tree" { print $2 }' \
		"$ROOT_DIR/dependencies/patches/$1/series.tsv"
}

# archive OUTPUT SDK TARGET: a one-member static archive for TARGET.
archive()
{
	object="$TEST_ROOT/object-$$-$(basename -- "$1").o"
	xcrun --sdk "$2" clang -target "$3" -c "$TEST_ROOT/fixture.c" -o "$object"
	rm -f -- "$1"
	xcrun ar rcs "$1" "$object"
}

# make_prefix PREFIX PLATFORM: a prefix that passes verification.
make_prefix()
{
	prefix=$1
	archives=$ARCHIVES
	headers=$HEADERS
	licenses=$LICENSES
	case "$2" in
	ios) sdk=iphoneos target=arm64-apple-ios26.0
		receipt=ios-device-x86-arm64.tsv
		archives="$ARCHIVES $FEXCORE_ARCHIVES"
		headers="$HEADERS $FEXCORE_HEADERS"
		licenses="$LICENSES $FEXCORE_LICENSES" ;;
	ios-simulator) sdk=iphonesimulator target=arm64-apple-ios26.0-simulator
		receipt=ios-simulator-x86-arm64.tsv ;;
	esac
	mkdir -p "$prefix/lib" "$prefix/share/uml-dependencies"
	for name in $archives; do
		archive "$prefix/lib/$name" "$sdk" "$target"
	done
	for header in $headers; do
		mkdir -p "$prefix/$(dirname -- "$header")"
		printf '%s\n' fixture >"$prefix/$header"
	done
	for license in $licenses; do
		mkdir -p "$prefix/share/uml-dependencies/licenses/$(dirname -- "$license")"
		printf '%s\n' fixture \
			>"$prefix/share/uml-dependencies/licenses/$license"
	done
	cp "$ROOT_DIR/dependencies/manifest.tsv" \
		"$prefix/share/uml-dependencies/manifest.tsv"
	cp "$FIXTURE_ROOT/dependencies/platforms/$receipt" \
		"$prefix/share/uml-dependencies/$receipt"
	{
		printf 'source\ttree\n'
		printf '%s\t%s\n' fex "$(series_tree fex)"
	} >"$prefix/share/uml-dependencies/source-trees.tsv"
}

copy_fixture()
{
	cp -R "$DEVICE" "$1"
}

command -v xcrun >/dev/null 2>&1 || fail "xcrun is required"
command -v python3 >/dev/null 2>&1 || fail "python3 is required"
printf '%s\n' 'int uml_ios_x86_fixture(void) { return 0; }' \
	>"$TEST_ROOT/fixture.c"
DEVICE="$TEST_ROOT/device"
SIMULATOR="$TEST_ROOT/simulator"
make_prefix "$DEVICE" ios
make_prefix "$SIMULATOR" ios-simulator
TREES="$DEVICE/share/uml-dependencies/source-trees.tsv"

verify "$DEVICE" ios >/dev/null || fail "a valid device prefix was rejected"
verify "$SIMULATOR" ios-simulator >/dev/null ||
	fail "a valid Simulator prefix was rejected"

expect_cmake_diagnostic "Unsupported iOS x86 platform" \
	verify "$DEVICE" macos
# The Simulator prefix has no FEXCore, which the device prefix must carry.
expect_cmake_diagnostic "lib/libFEXCore.a" verify "$SIMULATOR" ios

# Every archive is an arm64 archive for the platform at iOS 26.0.
CASE="$TEST_ROOT/simulator-as-device"
copy_fixture "$CASE"
for name in $ARCHIVES $FEXCORE_ARCHIVES; do
	archive "$CASE/lib/$name" iphonesimulator arm64-apple-ios26.0-simulator
done
expect_cmake_diagnostic "lib/libsoftfloat_3e.a" verify "$CASE" ios
CASE="$TEST_ROOT/device-as-simulator"
cp -R "$SIMULATOR" "$CASE"
for name in $ARCHIVES; do
	archive "$CASE/lib/$name" iphoneos arm64-apple-ios26.0
done
expect_cmake_diagnostic "lib/libsoftfloat_3e.a" verify "$CASE" ios-simulator

CASE="$TEST_ROOT/simulator-member"
copy_fixture "$CASE"
archive "$CASE/lib/libcephes_128bit.a" iphonesimulator \
	arm64-apple-ios26.0-simulator
expect_cmake_diagnostic "lib/libcephes_128bit.a" verify "$CASE" ios

CASE="$TEST_ROOT/old-deployment-target"
copy_fixture "$CASE"
archive "$CASE/lib/libsoftfloat_3e.a" iphoneos arm64-apple-ios18.0
expect_cmake_diagnostic "lib/libsoftfloat_3e.a" verify "$CASE" ios

# A prefix built at the macOS floor is a stale iOS prefix.
CASE="$TEST_ROOT/macos-floor-deployment-target"
copy_fixture "$CASE"
archive "$CASE/lib/libsoftfloat_3e.a" iphoneos arm64-apple-ios27.0
expect_cmake_diagnostic "lib/libsoftfloat_3e.a: minos 27.0" verify "$CASE" ios

CASE="$TEST_ROOT/intel-archive"
copy_fixture "$CASE"
archive "$CASE/lib/libcephes_128bit.a" iphonesimulator \
	x86_64-apple-ios26.0-simulator
expect_cmake_diagnostic "lib/libcephes_128bit.a" verify "$CASE" ios

# Each library is a static archive: a dynamic library under an archive's name
# is arm64 and built for the platform at iOS 26.0, and a consumer would load it
# at run time.
CASE="$TEST_ROOT/dylib-as-archive"
copy_fixture "$CASE"
printf '%s\n' 'int uml_ios_x86_dylib(void) { return 0; }' \
	>"$TEST_ROOT/dylib.c"
xcrun --sdk iphoneos clang -target arm64-apple-ios26.0 -dynamiclib \
	"$TEST_ROOT/dylib.c" -o "$TEST_ROOT/libdynamic.dylib"
rm -f -- "$CASE/lib/libcephes_128bit.a"
cp "$TEST_ROOT/libdynamic.dylib" "$CASE/lib/libcephes_128bit.a"
expect_cmake_diagnostic "lib/libcephes_128bit.a is not a static archive" \
	verify "$CASE" ios

# FEXCore, fmt and xxHash are archives for the device at iOS 26.0 too.
for name in $FEXCORE_ARCHIVES; do
	CASE="$TEST_ROOT/simulator-$name"
	copy_fixture "$CASE"
	archive "$CASE/lib/$name" iphonesimulator arm64-apple-ios26.0-simulator
	expect_cmake_diagnostic "lib/$name" verify "$CASE" ios
	CASE="$TEST_ROOT/missing-$name"
	copy_fixture "$CASE"
	rm "$CASE/lib/$name"
	expect_cmake_diagnostic "lib/$name" verify "$CASE" ios
done
CASE="$TEST_ROOT/old-fexcore-deployment-target"
copy_fixture "$CASE"
archive "$CASE/lib/libFEXCore.a" iphoneos arm64-apple-ios18.0
expect_cmake_diagnostic "lib/libFEXCore.a" verify "$CASE" ios
CASE="$TEST_ROOT/fexcore-dylib-as-archive"
copy_fixture "$CASE"
rm -f -- "$CASE/lib/libfmt.a"
cp "$TEST_ROOT/libdynamic.dylib" "$CASE/lib/libfmt.a"
expect_cmake_diagnostic "lib/libfmt.a is not a static archive" \
	verify "$CASE" ios

# FEXCore reaches executable memory through its embedder's hooks: no FEXCore
# archive may toggle the JIT write protection itself.
printf '%s\n' 'void pthread_jit_write_protect_np(int);' \
	'void uml_ios_x86_jit(void) { pthread_jit_write_protect_np(0); }' \
	>"$TEST_ROOT/jit.c"
for name in libFEXCore.a libFEXCore_Base.a libJemallocDummy.a; do
	CASE="$TEST_ROOT/jit-write-protect-$name"
	copy_fixture "$CASE"
	object="$TEST_ROOT/jit-object-$name.o"
	xcrun --sdk iphoneos clang -target arm64-apple-ios26.0 -c \
		"$TEST_ROOT/jit.c" -o "$object"
	rm -f -- "$CASE/lib/$name"
	xcrun ar rcs "$CASE/lib/$name" "$object"
	expect_cmake_diagnostic "lib/$name writes JIT memory outside the executable-memory owner" \
		verify "$CASE" ios
done

# The prefix holds its platform's archives and no other payload: the Simulator
# carries no FEXCore, and a library nothing declares is refused.
CASE="$TEST_ROOT/simulator-with-fexcore-archive"
cp -R "$SIMULATOR" "$CASE"
archive "$CASE/lib/libFEXCore.a" iphonesimulator \
	arm64-apple-ios26.0-simulator
expect_cmake_diagnostic "lib holds libFEXCore.a" verify "$CASE" ios-simulator
CASE="$TEST_ROOT/simulator-with-fexcore-headers"
cp -R "$SIMULATOR" "$CASE"
mkdir -p "$CASE/include/FEXCore/Core"
printf '%s\n' fixture >"$CASE/include/FEXCore/Core/Context.h"
expect_cmake_diagnostic "the iOS Simulator prefix carries FEXCore" \
	verify "$CASE" ios-simulator
CASE="$TEST_ROOT/simulator-with-xxhash-header"
cp -R "$SIMULATOR" "$CASE"
printf '%s\n' fixture >"$CASE/include/xxhash.h"
expect_cmake_diagnostic "the iOS Simulator prefix carries FEXCore" \
	verify "$CASE" ios-simulator
CASE="$TEST_ROOT/undeclared-device-archive"
copy_fixture "$CASE"
archive "$CASE/lib/libz.a" iphoneos arm64-apple-ios26.0
expect_cmake_diagnostic "lib holds" verify "$CASE" ios
CASE="$TEST_ROOT/undeclared-simulator-file"
cp -R "$SIMULATOR" "$CASE"
printf '%s\n' fixture >"$CASE/lib/libextra.dylib"
expect_cmake_diagnostic "lib holds" verify "$CASE" ios-simulator

# Each staged library carries its licence.
for license in $LICENSES $FEXCORE_LICENSES; do
	CASE="$TEST_ROOT/missing-licence-$(printf '%s' "$license" | tr / -)"
	copy_fixture "$CASE"
	rm "$CASE/share/uml-dependencies/licenses/$license"
	expect_cmake_diagnostic "licenses/$license" verify "$CASE" ios
done
CASE="$TEST_ROOT/simulator-missing-licence"
cp -R "$SIMULATOR" "$CASE"
rm "$CASE/share/uml-dependencies/licenses/fex/cephes-LICENSE"
expect_cmake_diagnostic "licenses/fex/cephes-LICENSE" \
	verify "$CASE" ios-simulator

# The receipt binds each header by digest.
CASE="$TEST_ROOT/edited-header"
copy_fixture "$CASE"
printf '%s\n' 'changed' >"$CASE/include/cephes_128bit.h"
expect_cmake_diagnostic "include/cephes_128bit.h has sha256" \
	verify "$CASE" ios
CASE="$TEST_ROOT/edited-opts-header"
copy_fixture "$CASE"
printf '%s\n' 'changed' >"$CASE/include/SoftFloat-3e/opts-GCC.h"
expect_cmake_diagnostic "include/SoftFloat-3e/opts-GCC.h has sha256" \
	verify "$CASE" ios
for header in $FEXCORE_HEADERS; do
	CASE="$TEST_ROOT/edited-$(printf '%s' "$header" | tr / -)"
	copy_fixture "$CASE"
	printf '%s\n' 'changed' >"$CASE/$header"
	expect_cmake_diagnostic "$header has sha256" verify "$CASE" ios
done
UNBOUND="$TEST_ROOT/unbound-source"
cp -R "$FIXTURE_ROOT" "$UNBOUND"
grep -v 'sha256:include/cephes_128bit.h' \
	"$FIXTURE_ROOT/dependencies/platforms/ios-device-x86-arm64.tsv" \
	>"$UNBOUND/dependencies/platforms/ios-device-x86-arm64.tsv"
CASE="$TEST_ROOT/unbound-header"
copy_fixture "$CASE"
cp "$UNBOUND/dependencies/platforms/ios-device-x86-arm64.tsv" \
	"$CASE/share/uml-dependencies/"
expect_cmake_diagnostic "binds no digest for include/cephes_128bit.h" \
	verify "$CASE" ios "$UNBOUND"

# Required payload is present and not a symlink.
CASE="$TEST_ROOT/missing-archive"
copy_fixture "$CASE"
rm "$CASE/lib/libsoftfloat_3e.a"
expect_cmake_diagnostic "lib/libsoftfloat_3e.a" verify "$CASE" ios

CASE="$TEST_ROOT/linked-header"
copy_fixture "$CASE"
rm "$CASE/include/cephes_128bit.h"
ln -s "$DEVICE/include/cephes_128bit.h" "$CASE/include/cephes_128bit.h"
expect_cmake_diagnostic "include/cephes_128bit.h" verify "$CASE" ios

# The installed platform receipt is the checked-in one, byte for byte.
CASE="$TEST_ROOT/edited-receipt"
copy_fixture "$CASE"
sed 's/^format\t2$/format\t3/' \
	"$DEVICE/share/uml-dependencies/ios-device-x86-arm64.tsv" \
	>"$CASE/share/uml-dependencies/ios-device-x86-arm64.tsv"
cmp -s "$DEVICE/share/uml-dependencies/ios-device-x86-arm64.tsv" \
	"$CASE/share/uml-dependencies/ios-device-x86-arm64.tsv" &&
	fail "the receipt fixture edit changed nothing"
expect_cmake_diagnostic "provenance does not match" verify "$CASE" ios

CASE="$TEST_ROOT/missing-receipt"
copy_fixture "$CASE"
rm "$CASE/share/uml-dependencies/ios-device-x86-arm64.tsv"
expect_cmake_diagnostic "share/uml-dependencies/ios-device-x86-arm64.tsv" \
	verify "$CASE" ios

# The prefix was built from the product's manifest rows, and only from them:
# a row of another product changes nothing.
CASE="$TEST_ROOT/changed-manifest-row"
copy_fixture "$CASE"
awk -F '\t' -v OFS='\t' '$1 == "fex" { $5 = "0000000" } { print }' \
	"$ROOT_DIR/dependencies/manifest.tsv" \
	>"$CASE/share/uml-dependencies/manifest.tsv"
expect_cmake_diagnostic "manifest rows do not match" verify "$CASE" ios
CASE="$TEST_ROOT/other-product-row"
copy_fixture "$CASE"
awk -F '\t' -v OFS='\t' '$1 == "libslirp" { $5 = "0000000" } { print }' \
	"$ROOT_DIR/dependencies/manifest.tsv" \
	>"$CASE/share/uml-dependencies/manifest.tsv"
verify "$CASE" ios >/dev/null ||
	fail "a changed row of another product invalidated the prefix"

# The patched FEX source records the tree its series records.
CASE="$TEST_ROOT/stale-fex"
copy_fixture "$CASE"
awk -F '\t' -v OFS='\t' \
	'$1 == "fex" { $2 = "0000000000000000000000000000000000000000" }
	{ print }' "$TREES" >"$CASE/share/uml-dependencies/source-trees.tsv"
expect_cmake_diagnostic "fex was built from tree" verify "$CASE" ios

CASE="$TEST_ROOT/missing-fex-tree"
copy_fixture "$CASE"
grep -v '^fex	' "$TREES" >"$CASE/share/uml-dependencies/source-trees.tsv"
expect_cmake_diagnostic "fex was built from tree ''" verify "$CASE" ios

CASE="$TEST_ROOT/extra-source-tree"
copy_fixture "$CASE"
printf 'glib\t%s\n' 0000000000000000000000000000000000000000 \
	>>"$CASE/share/uml-dependencies/source-trees.tsv"
expect_cmake_diagnostic "source trees list" verify "$CASE" ios

CASE="$TEST_ROOT/missing-source-trees"
copy_fixture "$CASE"
rm "$CASE/share/uml-dependencies/source-trees.tsv"
expect_cmake_diagnostic "source trees are missing" verify "$CASE" ios

printf '%s\n' "iOS x86 prefix verifier tests passed"
