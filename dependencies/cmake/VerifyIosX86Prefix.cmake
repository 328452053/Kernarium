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
    set(_with_fexcore FALSE)
elseif(PLATFORM STREQUAL "ios")
    set(_platform_receipt ios-device-x86-arm64.tsv)
    set(_mach_platform 2)
    set(_with_fexcore TRUE)
else()
    message(FATAL_ERROR "Unsupported iOS x86 platform: ${PLATFORM}")
endif()

# Both platforms carry the gadget engine's numeric libraries. The headers are
# the ones the engine includes, which the platform receipt binds by digest.
set(_archives libsoftfloat_3e.a libcephes_128bit.a)
set(_headers
    include/SoftFloat-3e/opts-GCC.h
    include/SoftFloat-3e/platform.h
    include/SoftFloat-3e/primitiveTypes.h
    include/SoftFloat-3e/softfloat.h
    include/SoftFloat-3e/softfloat_types.h
    include/cephes_128bit.h)
set(_licenses fex/LICENSE fex/cephes-LICENSE)
# The device alone carries FEXCore and what it is built with. FEXCore's three
# archives are the ones that must not write JIT memory themselves.
set(_fexcore_archives libFEXCore.a libFEXCore_Base.a libJemallocDummy.a)
set(_fexcore_support_archives libfmt.a libxxhash.a)
set(_fexcore_headers
    include/FEXCore/Core/Context.h
    include/FEXCore/Utils/AllocatorHooks.h
    include/FEXCore/Config/ConfigValues.inl
    include/FEXCore/IR/IRDefines.inc
    include/fmt/format.h
    include/xxhash.h
    include/ankerl/unordered_dense.h)
set(_fexcore_licenses fmt/LICENSE xxhash/LICENSE unordered-dense/LICENSE)
if(_with_fexcore)
    list(APPEND _archives ${_fexcore_archives} ${_fexcore_support_archives})
    list(APPEND _headers ${_fexcore_headers})
    list(APPEND _licenses ${_fexcore_licenses})
endif()

set(_required)
foreach(_archive IN LISTS _archives)
    list(APPEND _required "${PREFIX}/lib/${_archive}")
endforeach()
foreach(_header IN LISTS _headers)
    list(APPEND _required "${PREFIX}/${_header}")
endforeach()
foreach(_license IN LISTS _licenses)
    list(APPEND _required
        "${PREFIX}/share/uml-dependencies/licenses/${_license}")
endforeach()
uml_require_prefix_files(LABEL "iOS x86" FILES ${_required})

# The prefix holds its platform's archives and no other payload, so a
# Simulator prefix that carries FEXCore, and a library nothing declares, fail.
file(GLOB _lib_entries RELATIVE "${PREFIX}/lib" "${PREFIX}/lib/*")
set(_expected_entries ${_archives})
list(SORT _lib_entries)
list(SORT _expected_entries)
if(NOT _lib_entries STREQUAL _expected_entries)
    message(FATAL_ERROR
        "${PREFIX}/lib holds ${_lib_entries}, expected ${_expected_entries}")
endif()
if(NOT _with_fexcore)
    foreach(_fexcore_path IN ITEMS
            include/FEXCore include/fmt include/ankerl include/xxhash.h)
        if(EXISTS "${PREFIX}/${_fexcore_path}" OR
                IS_SYMLINK "${PREFIX}/${_fexcore_path}")
            message(FATAL_ERROR
                "the iOS Simulator prefix carries FEXCore: "
                "${PREFIX}/${_fexcore_path}")
        endif()
    endforeach()
endif()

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
foreach(_archive IN LISTS _archives)
    file(READ "${PREFIX}/lib/${_archive}" _magic LIMIT 8 HEX)
    if(NOT _magic STREQUAL "213c617263683e0a")
        message(FATAL_ERROR
            "${PREFIX}/lib/${_archive} is not a static archive")
    endif()
    uml_verify_apple_binary(PATH "${PREFIX}/lib/${_archive}"
        PLATFORM ${_mach_platform} MINOS 26.0)
endforeach()

# The first-party executable-memory owner is the only code that may write
# executable memory. FEXCore reaches it through its embedder's hooks, so no
# FEXCore archive may toggle the JIT write protection itself.
if(_with_fexcore)
    foreach(_archive IN LISTS _fexcore_archives)
        execute_process(
            COMMAND nm -u "${PREFIX}/lib/${_archive}"
            RESULT_VARIABLE _status
            OUTPUT_VARIABLE _imports
            ERROR_QUIET)
        if(NOT _status EQUAL 0)
            message(FATAL_ERROR
                "Could not list the symbols ${_archive} imports")
        endif()
        if(_imports MATCHES "_pthread_jit_write_protect_np")
            message(FATAL_ERROR
                "${PREFIX}/lib/${_archive} writes JIT memory outside the "
                "executable-memory owner")
        endif()
    endforeach()
endif()

# Each installed header is the one the receipt binds: they come from the pinned
# sources, and the receipt names their digests.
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
