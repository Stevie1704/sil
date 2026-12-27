# First Run

[Documentation index](README.md) · [Choose an integration](integrations.md)

This page gives the shortest path from an installed SiL to a passing
`sil check` and a sealed regression bundle for each integration type. Each
path has the same steps: prerequisites, build, author the Manifest,
validate, check, and seal a bundle. Each step links to the guide that gives
the full contract.

Select your path:

| You have | Path |
| --- | --- |
| C code that you build against SiL | [Native library](#native-library) |
| An executable vECU in C or C++ | [Process participant (vECU)](#process-participant-vecu) |
| An FMU | [FMU](#fmu) |

## Prerequisites

All paths need:

- An installed SiL: the wheel and the native development archive on `PATH`.
  [Install a release](getting-started.md#install-a-release) tells how.
- A C compiler as `cc`. Set `$CC` to use a different compiler.
- An empty working directory. Run the commands of a path from it.

## Seal a bundle

The last step of each path seals the checked Manifest in a regression
bundle, and runs the bundle one time. The step uses these commands:

1. `mkdir bundle` and `cp` put the Manifest and the files that it names in a
   new bundle directory.
2. `bundle.json` declares each bundle file with its role, the runner, and
   the environment of the Runs
   ([The declaration](regression-bundles.md#the-declaration)).
3. `sil bundle seal` digests the bundle and the runner. It writes
   `bundle.lock.json` and prints the lock digest. Keep that digest apart
   from the bundle, for `--expect-lock`.
4. `sil bundle run` verifies the bundle, runs each declared Run with its
   determinism check, and writes the evidence to `evidence/`
   ([Run and evidence](regression-bundles.md#run-and-evidence)).

The declarations on this page name only the bundle files and the runner.
For a regression, also declare the Python modules, native libraries and
executables that the Runs load
([What the seal closes, and what it does not](regression-bundles.md#what-the-seal-closes-and-what-it-does-not)).

These bundles run on the host that sealed them. To run bundles in CI, read
[Regression bundles in CI](ci.md). It adds the pinned runtime image, the
preparation in that image at the final bundle path, and a matrix of bundles
with a JUnit report.

## Native library

A Native participant is a shared library that the kernel loads in its own
process. It has no protocol cost. A crash in it ends the Run.
[Select Native or Process](integrations.md#select-native-or-process) compares
the two kinds.

1. `sil new participant --native` writes a C Participant and a `manifest.py`
   ([Start a Participant](running.md#start-a-participant)).
2. `manifest.py` compiles the library against the headers installed beside
   `sil-run` ([`participant.h`](../include/sil/participant.h)), then writes
   the Manifest.
3. `sil manifest validate` checks the Manifest without a Run
   ([Validate a Manifest](running.md#validate-a-manifest)).
4. `sil check` runs the Manifest two times and compares the Recordings
   ([Run contract](running.md#run-contract)).
5. The second block seals the Manifest and the library `brake.silp` in a
   bundle ([Seal a bundle](#seal-a-bundle)).

<!-- first-run:native -->
```sh
sil new participant --native brake
python3 brake/manifest.py brake/manifest.json
sil manifest validate brake/manifest.json
sil check brake/manifest.json
```

<!-- first-run:native-seal -->
```sh
mkdir bundle
cp brake/manifest.json brake/brake.silp bundle/
cat > bundle/bundle.json <<EOF
{"sil_bundle": 1, "name": "brake",
 "artifacts": {"manifest.json": "manifest", "brake.silp": "target"},
 "runtime": {"runner": "sil-run",
             "environment": {"PATH": "$(dirname "$(command -v sil-run)")"}},
 "runs": [{"name": "brake", "manifest": "manifest.json"}]}
EOF
sil bundle seal bundle
sil bundle run bundle -o evidence
```

Then replace the `step` function in `brake/participant.c` with the behavior of your
system under test. To bring an existing library with its own init and step
API, read [Shared-library participants](library.md).

## Process participant (vECU)

A Process participant is an executable that the kernel starts as a child
process and steps over the [Step protocol](step-protocol.md). In this
example, a C or C++ vECU links the
[Step client](step-protocol.md#step-client-for-c-and-c), which handles the
protocol lines.

To run the example below, use a wheel that exports `examples/step-client`
and the matching native development archive, which supplies
`include/sil/step_client.h` and `libsil_step_client.a`. The client files
for compiling and linking come from the native development archive. Use the
runtime image to run a Process executable built for its Linux platform.

SiL v0.4.0 shipped before the C/C++ Step client and its example. With v0.4.0,
run `sil docs step-protocol` to read the installed contract and implement the
protocol in your executable. To follow the commands below, build a checkout
that includes the client and
[install its wheel and native files into a staged prefix](getting-started.md#install-and-run-from-a-staged-prefix).

1. `sil examples` exports the `step-client` example: `participant.c`,
   `schemas.json` and `manifest.py` ([Installed examples](examples.md)).
2. `manifest.py` generates the Schema header with `silschema`, compiles
   `participant.c` against `include/sil/step_client.h` and
   `libsil_step_client.a`, and writes the Manifest
   ([Step client for C and C++](step-protocol.md#step-client-for-c-and-c)).
3. `sil manifest validate` checks the Manifest
   ([Validate a Manifest](running.md#validate-a-manifest)).
4. `sil check` runs the Manifest two times and compares the Recordings
   ([Run contract](running.md#run-contract)).
5. The second block seals the Manifest and the program `heartbeat` in a
   bundle ([Seal a bundle](#seal-a-bundle)). The Manifest names the program
   relative to its own directory, so the copy keeps it valid.

<!-- first-run:process -->
```sh
sil examples --dir examples
python3 examples/step-client/manifest.py examples/step-client/manifest.json
sil manifest validate examples/step-client/manifest.json
sil check examples/step-client/manifest.json
```

<!-- first-run:process-seal -->
```sh
mkdir bundle
cp examples/step-client/manifest.json examples/step-client/heartbeat bundle/
cat > bundle/bundle.json <<EOF
{"sil_bundle": 1, "name": "heartbeat",
 "artifacts": {"manifest.json": "manifest", "heartbeat": "target"},
 "runtime": {"runner": "sil-run",
             "environment": {"PATH": "$(dirname "$(command -v sil-run)")"}},
 "runs": [{"name": "heartbeat", "manifest": "manifest.json"}]}
EOF
sil bundle seal bundle
sil bundle run bundle -o evidence
```

Then call your vECU from `on_step` in `participant.c`, and declare its
Channels and Schemas in `schemas.json` and `manifest.py`.

An opaque POSIX vECU can read the wall clock or sleep. Then `sil check`
fails, because two Runs give different Recordings. To make it
deterministic without a change to its code, add `shim=True` to its
`add_process` call in `manifest.py`. The Clock shim then answers the libc
clock reads and sleeps of the vECU from Virtual time. It does not reach a
statically linked binary, or clock reads through direct system calls or the
vDSO. The shim is for Linux only.
[Virtual clock shim for opaque POSIX vECUs](process-participants.md#virtual-clock-shim-for-opaque-posix-vecus)
gives the contract and its boundaries, and
[Process participant command](process-participants.md#process-participant-command)
tells how the kernel finds the executable.

## FMU

The FMI importer drives an FMU as a Process participant. This path uses the
`fmu-replay` example: it builds a small FMU, `EgoMotion`, and replays a
recorded acceleration into it.

To use your own FMU, change the commands before you run them:

- Skip the `$CC` and `package.py` commands, and use your FMU in place of
  `EgoMotion.fmu`.
- Before you run `sil fmi replay`, edit `examples/fmu-replay/authoring.json`
  for the variables of your FMU. Replay validates the bindings against the
  FMU before it writes the Manifest, so the `EgoMotion` bindings fail for
  another FMU.
- Give a recorded input for your FMU to `sil recording csv`: a CSV file and
  its mapping.

The steps:

1. `$CC` and `package.py` build the example FMU for this host
   ([FMI 3.0 co-simulation importer](fmi.md#fmi-30-co-simulation-importer)).
2. `sil fmi inspect` tells whether the importer can drive the FMU, before
   any Run ([Inspecting an FMU before a Run](fmi.md#inspecting-an-fmu-before-a-run)).
3. `sil recording csv` converts the recorded input to a Recording
   ([Replay a timestamped CSV recording](recorded-input.md#replay-a-timestamped-csv-recording)).
4. `sil fmi replay` writes the Manifest from the authoring document
   `authoring.json`
   ([Replay recorded input into one FMU](recorded-input.md#replay-recorded-input-into-one-fmu)).
5. `sil manifest validate` checks the Manifest
   ([Validate a Manifest](running.md#validate-a-manifest)). `sil check`
   runs it two times and compares the Recordings
   ([Run contract](running.md#run-contract)).
6. The second block seals the Manifest, the FMU and the Recording in a
   bundle ([Seal a bundle](#seal-a-bundle)). The Manifest names the FMU and
   the Recording by absolute path. Thus the block copies them into the
   bundle, and `sil fmi replay` writes the Manifest again from the copies.
   The environment of the Runs also names the directory of `python3`,
   because the importer is a Python program.

<!-- first-run:fmu -->
```sh
sil examples --dir examples
"${CC:-cc}" -shared -fPIC -O2 -o EgoMotion.so examples/fmu-replay/ego_motion.c
python3 examples/fmu-replay/package.py EgoMotion.so -o EgoMotion.fmu
sil fmi inspect EgoMotion.fmu
sil recording csv examples/fmu-replay/mapping.json examples/fmu-replay/recorded.csv -o recorded.mcap
sil fmi replay examples/fmu-replay/authoring.json EgoMotion.fmu --recording recorded.mcap -o fmu-replay.json
sil manifest validate fmu-replay.json
sil check fmu-replay.json
```

<!-- first-run:fmu-seal -->
```sh
mkdir bundle
cp EgoMotion.fmu recorded.mcap bundle/
sil fmi replay examples/fmu-replay/authoring.json bundle/EgoMotion.fmu --recording bundle/recorded.mcap -o bundle/manifest.json
cat > bundle/bundle.json <<EOF
{"sil_bundle": 1, "name": "fmu-replay",
 "artifacts": {"manifest.json": "manifest", "EgoMotion.fmu": "target",
               "recorded.mcap": "recording"},
 "runtime": {"runner": "sil-run",
             "environment": {"PATH": "$(dirname "$(command -v sil-run)"):$(dirname "$(command -v python3)")"}},
 "runs": [{"name": "fmu-replay", "manifest": "manifest.json"}]}
EOF
sil bundle seal bundle
sil bundle run bundle -o evidence
```

To couple several FMUs, read [Coupling and substituting FMUs](fmu-coupling.md).
