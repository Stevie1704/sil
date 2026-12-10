"""The native-code gates in CI: warnings as errors and the sanitizer job (#438).

These read the workflow as text with tests/workflow_text.py.
"""

from __future__ import annotations

from workflow_text import ROOT, workflow_jobs

WARNINGS_AS_ERRORS = "-DCMAKE_COMPILE_WARNING_AS_ERROR=ON"


def test_each_build_job_treats_a_compiler_warning_as_an_error():
    jobs = workflow_jobs("ci.yml")
    for name in ("test", "test-arm64", "test-macos"):
        assert WARNINGS_AS_ERRORS in jobs[name], name


def test_user_builds_do_not_treat_a_compiler_warning_as_an_error():
    # A newer compiler in a release or developer build must not fail it.
    for path in ("Dockerfile", "Makefile"):
        assert "COMPILE_WARNING_AS_ERROR" not in (ROOT / path).read_text(), path
    cmake = (ROOT / "CMakeLists.txt").read_text()
    assert "set(CMAKE_COMPILE_WARNING_AS_ERROR" not in cmake
    assert "COMPILE_WARNING_AS_ERROR ON" not in cmake


def test_project_targets_compile_with_the_common_warnings():
    cmake = (ROOT / "CMakeLists.txt").read_text()
    assert "add_compile_options(-Wall -Wextra)" in cmake
    # The options apply to the subdirectories added after them, and the
    # third-party includes do not warn.
    assert cmake.index("add_compile_options(-Wall -Wextra)") < cmake.index(
        "add_subdirectory(kernel)")
    assert "INTERFACE_SYSTEM_INCLUDE_DIRECTORIES" in cmake


def test_sanitizer_job_runs_ctest_and_pytest_on_an_asan_ubsan_build():
    job = workflow_jobs("ci.yml")["sanitize"]
    # docs/agents/traps.md, "ASan on the ubuntu-26.04 runner".
    assert "sudo sysctl -w vm.mmap_rnd_bits=28" in job
    flags = "-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer"
    assert f'-DCMAKE_C_FLAGS="{flags}"' in job
    assert f'-DCMAKE_CXX_FLAGS="{flags}"' in job
    assert "-DCMAKE_BUILD_TYPE=RelWithDebInfo" in job
    assert "ctest --test-dir build-sanitize" in job
    # Absolute: Manifests name the libraries by this path.
    assert "SIL_BUILD_DIR: ${{ github.workspace }}/build-sanitize" in job
    assert ("LSAN_OPTIONS: suppressions=${{ github.workspace }}/tests/lsan_suppressions.txt"
            ":print_suppressions=0") in job
    assert "tests/test_determinism.py" in job
    assert "tests/test_source_scope_capture.py" in job


def test_lsan_suppressions_do_not_cover_kernel_allocations():
    # Participant libraries stay mapped until the leak check (-z nodelete),
    # so their frames have names, and no kernel frame needs a suppression.
    job = workflow_jobs("ci.yml")["sanitize"]
    for kind in ("SHARED", "MODULE"):
        assert f"-DCMAKE_{kind}_LINKER_FLAGS=-Wl,-z,nodelete" in job, kind
    suppressions = (ROOT / "tests" / "lsan_suppressions.txt").read_text()
    rules = [line for line in suppressions.splitlines()
             if line and not line.startswith("#")]
    assert rules == ["leak:sil_participant_init"]


def test_sanitizer_job_runs_the_clock_shim_tests_on_a_ubsan_only_build():
    # An ASan shim cannot enter the uninstrumented processes it is preloaded
    # into (docs/agents/traps.md); UBSan needs no runtime first in line.
    steps = workflow_jobs("ci.yml")["sanitize"].split("\n      - ")
    build = next(step for step in steps if "-B build-ubsan" in step)
    assert "-fsanitize=undefined -fno-sanitize-recover=all" in build
    assert "address" not in build
    run = next(step for step in steps
               if "SIL_BUILD_DIR: ${{ github.workspace }}/build-ubsan" in step)
    for selected in ("tests/test_clock_shim.py", "tests/test_region_lifetime.py",
                     "ClockShim"):
        assert selected in run, selected
