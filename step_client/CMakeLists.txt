# --- Step client (#444) ---
# libsil_step_client.a: the child side of the Step protocol for C and C++
# Process participants (include/sil/step_client.h). It is a development
# artifact of the native archive, not part of the runner: the kernel does not
# link it, and the runtime image does not build it.
add_library(sil_step_client STATIC sil_step_client.c)
target_include_directories(sil_step_client PUBLIC ${PROJECT_SOURCE_DIR}/include)
set_target_properties(sil_step_client PROPERTIES
  C_STANDARD 11
  C_STANDARD_REQUIRED ON
  C_EXTENSIONS OFF)
