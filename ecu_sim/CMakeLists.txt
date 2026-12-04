add_executable(ecu_sim main.cpp)
target_compile_features(ecu_sim PRIVATE cxx_std_17)
set_target_properties(ecu_sim PROPERTIES CXX_EXTENSIONS OFF)
target_compile_options(ecu_sim PRIVATE -Wall -Wextra -Wpedantic)
