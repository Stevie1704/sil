# Known traps

Agent sessions on this repo find these environment traps many times. They
are facts for contributors, not user docs. Each entry gives the symptom, then
the fix. Remove an entry when it is no longer true.

## Docker and proofs

- **Proof workspace under `/var/folders` or `/tmp`.** Symptom: a
  `proofs/*/run-proof.sh` script fails with `invalid mount config for type
  "bind": bind source path does not exist`, for a path that exists. Cause: the
  default workspace is `mktemp -d`, and Docker Desktop on macOS shares only
  `/Users`. Fix: give the workspace as the second argument, under `$HOME`, for
  example `./proofs/fmi-ls-bus/run-proof.sh "$PWD/proofs/fmi-ls-bus/evidence"
  "$HOME/.cache/sil-lsbus-ws"`. Delete the workspace after the run.
- **ACC FMI proofs on arm64.** Symptom: a local `proofs/acc-fmi/**` run or
  `acceptance-bundle.sh prepare` builds for minutes, then fails on the
  machine-class check. Cause: the PythonFMU3 archives contain only x86-64
  binaries, and the proofs require `x86_64` Linux. The legacy Docker builder
  ignores `--platform linux/amd64` for the multi-platform base digest, so the
  proof image builds as arm64. Fix: on an arm64 Mac, run
  only what needs no FMU binary (the gate tests, `ruff`, the `tests/` suite).
  CI on x86-64 is the real gate.
- **amd64 runtime image without buildx.** Symptom: the legacy builder says the
  base image `does not provide the specified platform`, or it builds arm64
  with no error. Fix: pass `--build-arg PYTHON_IMAGE=python@sha256:...` with
  the amd64 manifest of the pinned base index. The comment in
  `models/can/bundle.sh` gives the digest, and that script reads it from
  `CAN_RUNTIME_PYTHON_IMAGE`. Under qemu, `cc1plus` sometimes segfaults while
  it compiles the kernel. That is a flake: run the build again.
- **Sources missing from a selective Docker build stage.** Symptom: pytest
  passes locally, but a proof image fails at CMake generate or `stamp-python`.
  Some proof images copy selected directories before building the installed
  runtime, then copy the rest of the checkout later. Release stamping needs
  `examples/` alongside the Python sources and docs. Fix: copy required
  directories before the `RUN` that uses them; a later `COPY . .` is too late.
  For optional CMake targets, guard absent source directories with
  `if(EXISTS ...)`. `tests/test_release.py` checks the stamping inputs of the
  selective proof builds without running Docker.
- **Docker proofs copy the sources at start.** Symptom: a source edit made
  while a proof runs is not in its result. The committed `image-id.txt`
  changes with any source change. Fix: finish and commit the edits, then start
  the proof.
- **ASan on the ubuntu-26.04 runner.** Symptom: a sanitized binary prints
  `AddressSanitizer:DEADLYSIGNAL` many times and stops with a segmentation
  fault before its first output. Cause: the kernel randomizes mmap with
  32 bits, and the ASan shadow memory can collide with a mapping. A container
  uses the host kernel. Fix: run `sudo sysctl -w vm.mmap_rnd_bits=28` on the
  host before the job starts the container, as `can-model.yml` does.

## Native builds

- **macOS 27.0 SDK.** Symptom: linking a shared library fails with `ld: tapi
  error: malformed file ... libSystem.tbd: unknown architecture
  arm64e.x1-macos`. Targets already in `build/` hide it until something
  relinks. Fix: `export
  SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk` before
  builds and before tests that compile (the staged-install tests call `cc`).
  Do not change the repo to work around it.
- **ASan library in an uninstrumented process.** Symptom: on Linux, a test
  against an ASan build fails with `ASan runtime does not come first in
  initial library list`. Cause: the Clock shim is preloaded (`LD_PRELOAD`)
  into a Process participant such as Python, or a fixture library is loaded
  into Python through `ctypes`; that process has no ASan runtime. Fix: keep
  such tests off the ASan build. The `sanitize` job in `ci.yml` runs the
  Clock shim tests on a UBSan-only build, which has no such check; its
  comment names the tests. macOS does not show this failure.
- **LeakSanitizer reports Participant state.** Symptom: `sil-run` from an
  ASan build exits 1 with a leak allocated in `sil_participant_init`. Cause:
  the Native ABI has no teardown call, so this state lives until exit. Fix:
  `LSAN_OPTIONS=suppressions=$PWD/tests/lsan_suppressions.txt:print_suppressions=0`;
  the summary of used suppressions would change the stderr that tests
  compare. Also link with `-Wl,-z,nodelete`, as the `sanitize` job does: the
  runner unloads the libraries before the leak check, and the frames of an
  unloaded library have no name, so the suppression does not match. macOS
  does not detect leaks by default, so it does not show this failure.
- **`SIL_BUILD_DIR` must be absolute.** Symptom: with a relative value, Runs
  fail with `cannot resolve '<run dir>/build-.../toy_producer.silp'`. Cause:
  the Manifests name libraries by this path, and `sil-run` resolves it from
  each Participant's working directory.

## Flaky tests

Run a flaky test again alone before you investigate. If it passes and the
branch does not touch the code that it names, report it as intermittent.

## Measurement and expected values

- **Linux `maxrss` survives `exec`.** Symptom: on Linux, the `wait4` peak RSS
  of a Run started from Python is at least the driver's (about 40 MiB). macOS
  does not show this. Fix: start the Run from a small C launcher, as
  `proofs/adas-cost/run_measured.c` does.
- **FMU step time is a double sum.** Symptom: expected FMU timestamps differ
  by 1 ns at some Steps (for example 0.18 + 0.02 gives 199999999 ns). Cause:
  the Importer calls `fmi2DoStep(t/1e9, dt/1e9)`. Fix: compute an expected
  time as `t/1e9 + dt/1e9`, not `(t+dt)/1e9` or `k*step`.
