cmake_minimum_required(VERSION 3.16)
project(easysmx-x15-sim VERSION 1.0.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

add_library(x15_core STATIC
    src/json.cpp
    src/protocol.cpp
    src/simulator.cpp
    src/socket_server.cpp
    src/udp_telemetry.cpp
    src/uinput_pad.cpp
)
target_include_directories(x15_core PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include)

function(x15_warnings target)
    target_compile_options(${target} PRIVATE
        -Wall -Wextra -Wpedantic -Werror -Wshadow -Wconversion -Wsign-conversion)
endfunction()

x15_warnings(x15_core)

add_executable(x15-sim src/main_sim.cpp)
target_link_libraries(x15-sim PRIVATE x15_core)
x15_warnings(x15-sim)

add_executable(x15-ctl src/main_ctl.cpp)
target_link_libraries(x15-ctl PRIVATE x15_core)
x15_warnings(x15-ctl)

include(GNUInstallDirs)
install(TARGETS x15-sim x15-ctl RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})
install(PROGRAMS scripts/install-uinput-rule.sh DESTINATION ${CMAKE_INSTALL_BINDIR})

enable_testing()
add_executable(x15_tests
    tests/test_main.cpp
    tests/test_json.cpp
    tests/test_protocol.cpp
    tests/test_simulator.cpp
    tests/test_ipc.cpp
    tests/test_uinput.cpp
)
target_link_libraries(x15_tests PRIVATE x15_core)
target_include_directories(x15_tests PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/tests)
target_compile_definitions(x15_tests PRIVATE "X15_SOURCE_DIR=\"${CMAKE_SOURCE_DIR}\"")
x15_warnings(x15_tests)
add_test(NAME x15_tests COMMAND x15_tests)
