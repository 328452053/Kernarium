# SPDX-License-Identifier: GPL-2.0-or-later

if(NOT DEFINED PREFIX)
    message(FATAL_ERROR "PREFIX is required for dependency verification")
endif()
if(NOT DEFINED SOURCE_ROOT)
    message(FATAL_ERROR "SOURCE_ROOT is required for dependency verification")
endif()
if(NOT DEFINED PLATFORM)
    set(PLATFORM ios-simulator)
endif()
include("${CMAKE_CURRENT_LIST_DIR}/VerifyManifestProduct.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/VerifyPrefix.cmake")
if(PLATFORM STREQUAL "ios-simulator")
    set(_platform_receipt ios-simulator-x86-arm64.tsv)
    set(_mach_platform 7)
elseif(PLATFORM STREQUAL "ios")
    set(_platform_receipt ios-device-x86-arm64.tsv)
    set(_mach_platform 2)
else()
    message(FATAL_ERROR "Unsupported iOS x86 platform: ${PLATFORM}")
endif()

set(_required
    "${PREFIX}/lib/libsoftfloat_3e.a"
    "${PREFIX}/lib/libcephes_128bit.a"
    "${PREFIX}/include/SoftFloat-3e/softfloat.h"
    "${PREFIX}/include/SoftFloat-3e/softfloat_types.h"
    "${PREFIX}/include/cephes_128bit.h")
uml_require_prefix_files(LABEL "iOS x86" FILES ${_required})

uml_verify_dependency_manifest_product(
    SOURCE "${SOURCE_ROOT}/dependencies/manifest.tsv"
    INSTALLED "${PREFIX}/share/uml-dependencies/manifest.tsv"
    PRODUCT ios-x86
    LABEL "iOS x86")
uml_verify_source_trees(
    INSTALLED "${PREFIX}/share/uml-dependencies/source-trees.tsv"
    LABEL "iOS x86"
    SOURCE_ROOT "${SOURCE_ROOT}"
    PRODUCT ios-x86)
uml_verify_provenance_copy(
    LABEL "iOS x86"
    SOURCE "${SOURCE_ROOT}/dependencies/platforms/${_platform_receipt}"
    INSTALLED "${PREFIX}/share/uml-dependencies/${_platform_receipt}")

foreach(_archive IN ITEMS libsoftfloat_3e.a libcephes_128bit.a)
    uml_verify_apple_binary(PATH "${PREFIX}/lib/${_archive}"
        PLATFORM ${_mach_platform} MINOS 26.0)
endforeach()
