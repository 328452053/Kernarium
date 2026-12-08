# SPDX-License-Identifier: GPL-2.0-or-later
# Verify an installed offline lint-tools prefix in CMake script mode (cmake -P).
# Script mode sets no policy version, so this file avoids list membership
# operators that require CMP0057 and uses list(FIND ...) instead.

foreach(_uml_var IN ITEMS PREFIX MANIFEST LLVM_MANIFEST)
    if(NOT DEFINED ${_uml_var} OR "${${_uml_var}}" STREQUAL "")
        message(FATAL_ERROR
            "${_uml_var} is required for lint-tools prefix verification")
    endif()
endforeach()

if(NOT EXISTS "${MANIFEST}" OR IS_SYMLINK "${MANIFEST}" OR
   IS_DIRECTORY "${MANIFEST}")
    message(FATAL_ERROR
        "Lint-tools archive manifest is missing or invalid: ${MANIFEST}")
endif()
if(NOT EXISTS "${LLVM_MANIFEST}" OR IS_SYMLINK "${LLVM_MANIFEST}" OR
   IS_DIRECTORY "${LLVM_MANIFEST}")
    message(FATAL_ERROR
        "LLVM archive manifest is missing or invalid: ${LLVM_MANIFEST}")
endif()

set(_uml_prep_hint
    "Prepare archives and build the prefix:\n  dependencies/prepare.sh --archive-manifest dependencies/lint-tools/archives.tsv\n  dependencies/prepare.sh --archive-manifest dependencies/llvm/archives.tsv\n  dependencies/build-lint-tools.sh --prefix ${PREFIX}")

if(NOT EXISTS "${PREFIX}" OR IS_SYMLINK "${PREFIX}" OR
   NOT IS_DIRECTORY "${PREFIX}")
    message(FATAL_ERROR
        "Lint-tools prefix is missing or a symlink: ${PREFIX}\n${_uml_prep_hint}")
endif()

set(_uml_receipt "${PREFIX}/receipt.env")
if(NOT EXISTS "${_uml_receipt}" OR IS_SYMLINK "${_uml_receipt}" OR
   IS_DIRECTORY "${_uml_receipt}")
    message(FATAL_ERROR
        "Lint-tools receipt is missing or a symlink: ${_uml_receipt}\n${_uml_prep_hint}")
endif()

file(READ "${_uml_receipt}" _uml_receipt_content)
string(REPLACE "\r\n" "\n" _uml_receipt_content "${_uml_receipt_content}")
string(REPLACE ";" "__UML_SEMICOLON__" _uml_receipt_content
    "${_uml_receipt_content}")
string(REPLACE "\n" ";" _uml_receipt_rows "${_uml_receipt_content}")

set(_uml_seen_keys "")
foreach(_uml_row IN LISTS _uml_receipt_rows)
    string(REPLACE "__UML_SEMICOLON__" ";" _uml_row "${_uml_row}")
    if(_uml_row MATCHES "^#" OR _uml_row STREQUAL "")
        continue()
    endif()
    if(NOT _uml_row MATCHES "^([A-Z0-9_]+)=(('[^']*')|([0-9a-zA-Z]+))$")
        message(FATAL_ERROR
            "Malformed lint-tools receipt row in ${_uml_receipt}: ${_uml_row}\n${_uml_prep_hint}")
    endif()
    set(_uml_key "${CMAKE_MATCH_1}")
    set(_uml_raw "${CMAKE_MATCH_2}")
    list(FIND _uml_seen_keys "${_uml_key}" _uml_dup_index)
    if(NOT _uml_dup_index EQUAL -1)
        message(FATAL_ERROR
            "Duplicate lint-tools receipt key ${_uml_key} in ${_uml_receipt}\n${_uml_prep_hint}")
    endif()
    list(APPEND _uml_seen_keys "${_uml_key}")
    if(_uml_raw MATCHES "^'(.*)'$")
        set(_uml_val "${CMAKE_MATCH_1}")
    else()
        set(_uml_val "${_uml_raw}")
    endif()
    set("_uml_receipt_val_${_uml_key}" "${_uml_val}")
endforeach()

if(NOT DEFINED _uml_receipt_val_LINT_TOOLS_RECEIPT_SCHEMA OR
   NOT "${_uml_receipt_val_LINT_TOOLS_RECEIPT_SCHEMA}" STREQUAL "1")
    message(FATAL_ERROR
        "Unsupported lint-tools receipt schema in ${_uml_receipt}\n${_uml_prep_hint}")
endif()

file(SHA256 "${MANIFEST}" _uml_expected_lint_sha256)
if(NOT DEFINED _uml_receipt_val_LINT_TOOLS_MANIFEST_SHA256 OR
   NOT "${_uml_receipt_val_LINT_TOOLS_MANIFEST_SHA256}" STREQUAL "${_uml_expected_lint_sha256}")
    message(FATAL_ERROR
        "Lint-tools manifest digest mismatch in ${_uml_receipt} (expected ${_uml_expected_lint_sha256})\n${_uml_prep_hint}")
endif()

file(SHA256 "${LLVM_MANIFEST}" _uml_expected_llvm_sha256)
if(NOT DEFINED _uml_receipt_val_LLVM_MANIFEST_SHA256 OR
   NOT "${_uml_receipt_val_LLVM_MANIFEST_SHA256}" STREQUAL "${_uml_expected_llvm_sha256}")
    message(FATAL_ERROR
        "LLVM manifest digest mismatch in ${_uml_receipt} (expected ${_uml_expected_llvm_sha256})\n${_uml_prep_hint}")
endif()

set(_uml_tools
    "clang-format:CLANG_FORMAT"
    "ruff:RUFF"
    "gersemi:GERSEMI"
    "shfmt:SHFMT"
    "shellcheck:SHELLCHECK"
    "swiftlint:SWIFTLINT"
    "rumdl:RUMDL")

foreach(_uml_entry IN LISTS _uml_tools)
    string(REPLACE ":" ";" _uml_pair "${_uml_entry}")
    list(GET _uml_pair 0 _uml_tool_name)
    list(GET _uml_pair 1 _uml_tool_key)
    set(_uml_tool_path "${PREFIX}/bin/${_uml_tool_name}")
    if(NOT EXISTS "${_uml_tool_path}" OR IS_SYMLINK "${_uml_tool_path}" OR
       IS_DIRECTORY "${_uml_tool_path}")
        message(FATAL_ERROR
            "Lint-tools binary is missing or invalid: ${_uml_tool_path}\n${_uml_prep_hint}")
    endif()
    set(_uml_sha_var "_uml_receipt_val_TOOL_${_uml_tool_key}_SHA256")
    set(_uml_ver_var "_uml_receipt_val_TOOL_${_uml_tool_key}_VERSION")
    if(NOT DEFINED ${_uml_sha_var})
        message(FATAL_ERROR
            "Missing or malformed SHA-256 for ${_uml_tool_name} in ${_uml_receipt}\n${_uml_prep_hint}")
    endif()
    set(_uml_expected_sha "${${_uml_sha_var}}")
    string(LENGTH "${_uml_expected_sha}" _uml_sha_len)
    if(NOT _uml_sha_len EQUAL 64 OR
       NOT "${_uml_expected_sha}" MATCHES "^[0-9a-f]+$")
        message(FATAL_ERROR
            "Missing or malformed SHA-256 for ${_uml_tool_name} in ${_uml_receipt}\n${_uml_prep_hint}")
    endif()
    if(NOT DEFINED ${_uml_ver_var} OR "${${_uml_ver_var}}" STREQUAL "")
        message(FATAL_ERROR
            "Missing version for ${_uml_tool_name} in ${_uml_receipt}\n${_uml_prep_hint}")
    endif()
    file(SHA256 "${_uml_tool_path}" _uml_actual_sha256)
    if(NOT "${_uml_actual_sha256}" STREQUAL "${_uml_expected_sha}")
        message(FATAL_ERROR
            "SHA-256 mismatch for ${_uml_tool_path}: got ${_uml_actual_sha256}, receipt recorded ${_uml_expected_sha}\n${_uml_prep_hint}")
    endif()
endforeach()
