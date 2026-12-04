cmake_minimum_required(VERSION 3.16)
project(can_ecu_diagnostic LANGUAGES CXX)

if(NOT CMAKE_SYSTEM_NAME STREQUAL "Linux")
    message(FATAL_ERROR "Raw SocketCAN requires Linux. Build inside Linux or WSL2.")
endif()

add_subdirectory(ecu_sim)
