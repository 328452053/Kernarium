# SPDX-License-Identifier: GPL-2.0-or-later

# The x86-64 gadget engine's numeric libraries for an iOS runtime that carries
# the x86_64 userspace slice: SoftFloat 3e and the 128-bit Cephes functions.
# The macOS product takes the same two libraries from its one dependency
# prefix (UmlThirdPartyTargets.cmake), under the same target names.
include_guard(GLOBAL)

if(UML_APPLE_PLATFORM STREQUAL "ios")
    set(_uml_ios_x86_default_prefix
        "${PROJECT_SOURCE_DIR}/.build/dependencies/ios-device-arm64/x86")
else()
    set(_uml_ios_x86_default_prefix
        "${PROJECT_SOURCE_DIR}/.build/dependencies/ios-simulator-arm64/x86")
endif()
set(UML_IOS_X86_DEPENDENCY_PREFIX
    "${_uml_ios_x86_default_prefix}"
    CACHE PATH
    "Verified SoftFloat and Cephes prefix for the x86_64 userspace runtime")

set(_uml_ios_x86_include "${UML_IOS_X86_DEPENDENCY_PREFIX}/include")
set(_uml_ios_x86_lib "${UML_IOS_X86_DEPENDENCY_PREFIX}/lib")
set(_uml_ios_x86_inputs
    "${_uml_ios_x86_lib}/libsoftfloat_3e.a"
    "${_uml_ios_x86_lib}/libcephes_128bit.a"
    "${_uml_ios_x86_include}/SoftFloat-3e/softfloat.h"
    "${_uml_ios_x86_include}/cephes_128bit.h")
foreach(_uml_ios_x86_input IN LISTS _uml_ios_x86_inputs)
    if(NOT EXISTS "${_uml_ios_x86_input}")
        message(FATAL_ERROR
            "Missing iOS x86 dependency: ${_uml_ios_x86_input}. Run "
            "dependencies/build-ios-x86.sh first.")
    endif()
endforeach()

include("${CMAKE_CURRENT_LIST_DIR}/UmlThirdPartyTargets.cmake")

_uml_import_static_dependency(softfloat "${_uml_ios_x86_lib}/libsoftfloat_3e.a"
    ALIAS UML::ThirdPartySoftFloat
    INCLUDES "${_uml_ios_x86_include}"
    DEFINITIONS
        FEXCORE_PRESERVE_ALL_ATTR=
        FEXCORE_HAS_PRESERVE_ALL_ATTR=0
        SOFTFLOAT_FAST_INT64=1)

_uml_import_static_dependency(cephes_128bit
    "${_uml_ios_x86_lib}/libcephes_128bit.a"
    ALIAS UML::ThirdPartyCephes128
    INCLUDES "${_uml_ios_x86_include}"
    LINKS UML::ThirdPartySoftFloat)

add_custom_target(uml_ios_x86_prefix_verify
    COMMAND "${CMAKE_COMMAND}"
        -DPREFIX=${UML_IOS_X86_DEPENDENCY_PREFIX}
        -DSOURCE_ROOT=${PROJECT_SOURCE_DIR}
        -DPLATFORM=${UML_APPLE_PLATFORM}
        -P ${CMAKE_CURRENT_LIST_DIR}/VerifyIosX86Prefix.cmake
    DEPENDS ${_uml_ios_x86_inputs}
    COMMENT "Checking the pinned iOS x86 dependency prefix"
    VERBATIM)
