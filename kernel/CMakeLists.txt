set(SIL_KERNEL_SOURCES
  src/main.cpp
  src/manifest.cpp
  src/interceptor.cpp
  src/engine.cpp
  src/failure_report.cpp
  src/inherited_descriptors.cpp
  src/clock_shim.cpp
  src/mapped_region.cpp
  src/owned_directory.cpp
  src/native_participant.cpp
  src/channel_arenas.cpp
  src/process_participant.cpp
  src/process_spawn.cpp
  src/provenance.cpp
  src/run_signal.cpp
  src/mcap_recording.cpp
  src/recording_file.cpp
  src/replayer.cpp)

# The one SHA-256 backend (#325). libcrypto is linked statically: a shared copy
# would enter the process of each Native Participant and could take the place
# of the OpenSSL that a Participant expects. See docs/architecture.md.
set(OPENSSL_USE_STATIC_LIBS TRUE)
# Homebrew keeps OpenSSL out of the default search path. macOS is a development
# host only (SUPPORT.md).
if(APPLE AND NOT OPENSSL_ROOT_DIR AND EXISTS /opt/homebrew/opt/openssl@3)
  set(OPENSSL_ROOT_DIR /opt/homebrew/opt/openssl@3)
endif()
find_package(OpenSSL 3.0 REQUIRED COMPONENTS Crypto)
add_library(sil_sha256 STATIC src/sha256.cpp)
target_include_directories(sil_sha256 PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_link_libraries(sil_sha256 PRIVATE OpenSSL::Crypto)

add_executable(sil-run ${SIL_KERNEL_SOURCES})
target_include_directories(sil-run PRIVATE ${PROJECT_SOURCE_DIR}/include)
target_link_libraries(sil-run PRIVATE nlohmann_json::nlohmann_json mcap_headers sil_sha256)

# The same kernel with routing test instrumentation compiled in (issues #61,
# #75): payload-copy counts plus subscriber-route queue counters.
# It is a second binary rather than a runtime switch so the production runner
# carries no counter, no branch, and no reporting code on the routing path; the
# routing baseline reports copy counts from this one and wall-clock from
# sil-run. See docs/bench/large-message-routing-baseline.md.
# Per #63 this is the whole counter surface: a Run reproduces exactly, so a
# question about pool or route pressure is answered by re-running it here
# rather than by exporting metrics from the production runner. That the two
# binaries agree on exit code and Recording bytes is asserted per determinism
# fixture in tests/test_determinism.py (#82), not assumed here.
add_executable(sil-run-instrumented
  ${SIL_KERNEL_SOURCES} src/copy_counters.cpp)
target_include_directories(sil-run-instrumented PRIVATE ${PROJECT_SOURCE_DIR}/include)
target_compile_definitions(sil-run-instrumented PRIVATE SIL_COPY_COUNTERS)
target_link_libraries(sil-run-instrumented
  PRIVATE nlohmann_json::nlohmann_json mcap_headers sil_sha256)

# The same kernel with the opt-in Run diagnostics collector compiled in
# (#299, #300). It is the supported, installed measurement runner; #63's
# separate-build rationale still holds, so sil-run keeps no clock read, counter
# or branch on the activation path. See
# docs/adr/0004-opt-in-run-diagnostics-runner.md.
add_executable(sil-run-diagnostics
  ${SIL_KERNEL_SOURCES} src/run_diagnostics.cpp src/diagnostics_stats.cpp
  src/observation_log.cpp
  src/resource_usage.cpp)
target_include_directories(sil-run-diagnostics PRIVATE ${PROJECT_SOURCE_DIR}/include)
target_compile_definitions(sil-run-diagnostics PRIVATE SIL_RUN_DIAGNOSTICS)
target_link_libraries(sil-run-diagnostics
  PRIVATE nlohmann_json::nlohmann_json mcap_headers sil_sha256)

# The process a supervisor starts sil-run-diagnostics through (#301). It is
# plain C with no allocation, so it is small when it forks the runner: on
# Linux a peak RSS survives exec, and the runner's record must not inherit a
# large supervisor's high-water mark.
add_executable(sil-diagnostics-launcher src/diagnostics_launcher.c)

set(SIL_RELEASE_DEFINITIONS
  SIL_VERSION="${SIL_VERSION}"
  SIL_SOURCE_REPOSITORY="${SIL_SOURCE_REPOSITORY}"
  SIL_SOURCE_REVISION="${SIL_SOURCE_REVISION}"
  SIL_LICENSE_IDENTIFIER="Apache-2.0")
target_compile_definitions(sil-run PRIVATE ${SIL_RELEASE_DEFINITIONS})
target_compile_definitions(sil-run-instrumented PRIVATE ${SIL_RELEASE_DEFINITIONS})
target_compile_definitions(sil-run-diagnostics PRIVATE ${SIL_RELEASE_DEFINITIONS})

# The runner is installed in the conventional executable directory and the
# shim in the conventional library directory.  The runner carries the
# relative library directory as a configure-time value so its runtime lookup
# follows custom GNUInstallDirs settings as well as the default layout.
set(SIL_INSTALL_DEFINITIONS
  SIL_INSTALL_BINDIR="${CMAKE_INSTALL_BINDIR}"
  SIL_INSTALL_LIBDIR="${CMAKE_INSTALL_LIBDIR}")
target_compile_definitions(sil-run PRIVATE ${SIL_INSTALL_DEFINITIONS})
target_compile_definitions(sil-run-instrumented PRIVATE ${SIL_INSTALL_DEFINITIONS})
target_compile_definitions(sil-run-diagnostics PRIVATE ${SIL_INSTALL_DEFINITIONS})

install(TARGETS sil-run sil-run-diagnostics sil-diagnostics-launcher
  RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})
