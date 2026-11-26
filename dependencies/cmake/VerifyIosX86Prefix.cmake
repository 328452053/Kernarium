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

# The headers the engine includes, which the platform receipt binds by digest.
set(_headers
    include/SoftFloat-3e/opts-GCC.h
    include/SoftFloat-3e/platform.h
    include/SoftFloat-3e/primitiveTypes.h
    include/SoftFloat-3e/softfloat.h
    include/SoftFloat-3e/softfloat_types.h
    include/cephes_128bit.h)
set(_required
    "${PREFIX}/lib/libsoftfloat_3e.a"
    "${PREFIX}/lib/libcephes_128bit.a")
foreach(_header IN LISTS _headers)
    list(APPEND _required "${PREFIX}/${_header}")
endforeach()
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

# The receipt says the libraries link statically: each is an archive, not a
# dynamic library under an archive's name, which a consumer would load at run
# time through an @rpath dependency.
foreach(_archive IN ITEMS libsoftfloat_3e.a libcephes_128bit.a)
    file(READ "${PREFIX}/lib/${_archive}" _magic LIMIT 8 HEX)
    if(NOT _magic STREQUAL "213c617263683e0a")
        message(FATAL_ERROR
            "${PREFIX}/lib/${_archive} is not a static archive")
    endif()
    uml_verify_apple_binary(PATH "${PREFIX}/lib/${_archive}"
        PLATFORM ${_mach_platform} MINOS 26.0)
endforeach()

# Each installed header is the one the receipt binds: they come from the pinned
# FEX tree, and the receipt names their digests.
file(STRINGS "${SOURCE_ROOT}/dependencies/platforms/${_platform_receipt}"
    _receipt_rows)
set(_bound_headers "")
foreach(_row IN LISTS _receipt_rows)
    if(_row MATCHES "^sha256:([^\t]+)\t([0-9a-f]+)$")
        set(_header "${CMAKE_MATCH_1}")
        set(_expected "${CMAKE_MATCH_2}")
        list(APPEND _bound_headers "${_header}")
        uml_require_prefix_files(LABEL "iOS x86" FILES
            "${PREFIX}/${_header}")
        file(SHA256 "${PREFIX}/${_header}" _actual)
        if(NOT _actual STREQUAL _expected)
            message(FATAL_ERROR
                "${PREFIX}/${_header} has sha256 ${_actual}, not the "
                "${_expected} that ${_platform_receipt} binds")
        endif()
    endif()
endforeach()
# list(FIND), not if(IN_LIST): a script run with cmake -P sets no policy
# version, so CMP0057 is unset and IN_LIST is not an operator.
foreach(_header IN LISTS _headers)
    list(FIND _bound_headers "${_header}" _bound_at)
    if(_bound_at EQUAL -1)
        message(FATAL_ERROR
            "${_platform_receipt} binds no digest for ${_header}")
    endif()
endforeach()
