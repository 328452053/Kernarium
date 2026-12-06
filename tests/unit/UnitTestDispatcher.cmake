# SPDX-License-Identifier: GPL-2.0-or-later

include_guard(GLOBAL)

# Each case keeps its own translation unit and runs in a separate CTest
# process. Generate the dispatcher from the cases the suite registers.
function(uml_add_unit_dispatcher TARGET)
    set(_source "${CMAKE_CURRENT_BINARY_DIR}/${TARGET}_main.cpp")
    add_executable(${TARGET} "${_source}")
    file(GENERATE OUTPUT "${_source}" CONTENT
"#include <cstdio>
#include <cstdlib>
#include <string_view>

$<TARGET_PROPERTY:${TARGET},UML_DISPATCH_DECLARATIONS>
int main(int argc, char** argv)
{
    if (argc == 2) {
        const std::string_view test = argv[1];
$<TARGET_PROPERTY:${TARGET},UML_DISPATCH_CASES>    }
    std::fputs(\"Expected one registered test name\\n\", stderr);
    return EXIT_FAILURE;
}
")
endfunction()

function(uml_add_unit_dispatch_case TARGET TEST SOURCE)
    string(MAKE_C_IDENTIFIER "uml_test_${TEST}" _entry)
    # Rename only this source's entry point. Test binaries embedding shader
    # programs or assembly strings keep those programs as written.
    set_property(SOURCE "${SOURCE}" APPEND PROPERTY COMPILE_DEFINITIONS
        "main=${_entry}")
    target_sources(${TARGET} PRIVATE "${SOURCE}")
    set_property(TARGET ${TARGET} APPEND_STRING PROPERTY
        UML_DISPATCH_DECLARATIONS "int ${_entry}();\n")
    set_property(TARGET ${TARGET} APPEND_STRING PROPERTY
        UML_DISPATCH_CASES "        if (test == \"${TEST}\") return ${_entry}();\n")
endfunction()
