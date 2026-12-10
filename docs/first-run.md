# First Run

[Documentation index](README.md) · [Choose an integration](integrations.md)

This page gives the shortest path from an installed SiL to a passing
`sil check` for each integration type. Each path has the same steps:
prerequisites, build, author the Manifest, validate, check, and seal a
bundle. Each step links to the guide that gives the full contract.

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
5. Seal the Manifest and its inputs in a regression bundle
   ([Prepare](regression-bundles.md#prepare)). Then run the sealed bundle
   in CI with the pinned runtime image ([Regression bundles in CI](ci.md)).
   This step has no command below, because the preparation script is
   specific to your inputs.

<!-- first-run:native -->
```sh
sil new participant --native brake
python3 brake/manifest.py brake/manifest.json
sil manifest validate brake/manifest.json
sil check brake/manifest.json
```

Then replace the `step` function in `brake/participant.c` with the behavior of your
system under test. To bring an existing library with its own init and step
API, read [Shared-library participants](library.md).

## Process participant (vECU)

A Process participant is an executable that the kernel starts as a child
process and steps over the [Step protocol](step-protocol.md). A C or C++
vECU links the [Step client](step-protocol.md#step-client-for-c-and-c): the
client reads and writes the protocol lines, and your code gives only the
behavior.

1. `sil examples` exports the `step-client` example: `participant.c`,
   `schemas.json` and `manifest.py`.
2. `manifest.py` generates the Schema header with `silschema`, compiles
   `participant.c` against `include/sil/step_client.h` and
   `libsil_step_client.a`, and writes the Manifest.
3. `sil manifest validate` checks the Manifest
   ([Validate a Manifest](running.md#validate-a-manifest)).
4. `sil check` runs the Manifest two times and compares the Recordings.
5. Seal the Manifest and its inputs in a regression bundle
   ([Prepare](regression-bundles.md#prepare)). Then run the sealed bundle
   in CI with the pinned runtime image ([Regression bundles in CI](ci.md)).
   This step has no command below, because the preparation script is
   specific to your inputs.

<!-- first-run:process -->
```sh
sil examples --dir examples
python3 examples/step-client/manifest.py examples/step-client/manifest.json
sil manifest validate examples/step-client/manifest.json
sil check examples/step-client/manifest.json
```

Then call your vECU from `on_step` in `participant.c`, and declare its
Channels and Schemas in `schemas.json` and `manifest.py`.

An opaque POSIX vECU can read the wall clock or sleep. Then `sil check`
fails, because two Runs give different Recordings. To make it
deterministic without a change to its code, add `shim=True` to its
`add_process` call in `manifest.py`. The Clock shim then answers its clock
reads from Virtual time. The shim is for Linux only.
[Virtual clock shim for opaque POSIX vECUs](process-participants.md#virtual-clock-shim-for-opaque-posix-vecus)
gives the contract, and
[Process participant command](process-participants.md#process-participant-command)
tells how the kernel finds the executable.

## FMU

The FMI importer drives an FMU as a Process participant. This path uses the
`fmu-replay` example: it builds a small FMU, `EgoMotion`, and replays a
recorded acceleration into it. With your own FMU, skip the `cc` and
`package.py` commands, and use your FMU in place of `EgoMotion.fmu`.

1. `cc` and `package.py` build the example FMU for this host.
2. `sil fmi inspect` tells whether the importer can drive the FMU, before
   any Run ([Inspecting an FMU before a Run](fmi.md#inspecting-an-fmu-before-a-run)).
3. `sil recording csv` converts the recorded input to a Recording
   ([Replay a timestamped CSV recording](recorded-input.md#replay-a-timestamped-csv-recording)).
4. `sil fmi replay` writes the Manifest from the authoring document
   `authoring.json`
   ([Replay recorded input into one FMU](recorded-input.md#replay-recorded-input-into-one-fmu)).
5. `sil manifest validate` and `sil check` validate and check the Manifest.
6. Seal the Manifest and its inputs in a regression bundle
   ([Prepare](regression-bundles.md#prepare)). Then run the sealed bundle
   in CI with the pinned runtime image ([Regression bundles in CI](ci.md)).
   This step has no command below, because the preparation script is
   specific to your inputs.

<!-- first-run:fmu -->
```sh
sil examples --dir examples
cc -shared -fPIC -O2 -o EgoMotion.so examples/fmu-replay/ego_motion.c
python3 examples/fmu-replay/package.py EgoMotion.so -o EgoMotion.fmu
sil fmi inspect EgoMotion.fmu
sil recording csv examples/fmu-replay/mapping.json examples/fmu-replay/recorded.csv -o recorded.mcap
sil fmi replay examples/fmu-replay/authoring.json EgoMotion.fmu --recording recorded.mcap -o fmu-replay.json
sil manifest validate fmu-replay.json
sil check fmu-replay.json
```

Then edit `authoring.json` for the variables of your FMU. To couple
several FMUs, read [Coupling and substituting FMUs](fmu-coupling.md).
