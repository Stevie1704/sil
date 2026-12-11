# Running simulations

[Documentation index](README.md) · [Repository overview](../README.md)

Commands below use the installed wheel and native runtime on `PATH` and run
from the directory containing your Manifest. A source checkout is not needed.

## Run contract

One run = `sil-run manifest.json -o out.mcap`:

- **Kernel** (C++20): central virtual-time master, two-tier scheduling
  (periodic tasks for native code, `step(t, Δt)` for opaque vECUs), typed
  pub/sub channels with explicit per-channel latency (default: unit delay —
  in-slot execution order cannot change outputs).
- **Native participants**: shared libraries against a small stable C ABI
  ([include/sil/participant.h](../include/sil/participant.h)), loaded via the
  manifest.
- **Out-of-process participants**: any executable speaking a JSON-lines
  step protocol on stdin/stdout; `sil.participant` provides the Python side.
  The normative line and payload contract is in
  [docs/step-protocol.md](step-protocol.md).
- **Recording**: uncompressed MCAP, virtual timestamps only, manifest hash
  embedded; bit-diff of two runs = determinism check.
- **Manifest**: canonical JSON, SHA-256 hashed, the single execution input.
  Built and validated with the `sil.manifest` Python builder.
- **Test API**: tests are scheduled participants (`sil.testing` +
  `sil.participant`) run under pytest; an in-simulation assertion failure
  aborts the run non-zero and fails the pytest test with that message.
- **Determinism check**: `sil check manifest.json`
  runs twice and bit-compares (exit 3 on violation). Enforced in CI.
- **Declared memory footprint**: `sil footprint manifest.json` reports
  the worst-case payload memory a manifest promises, from route capacities and
  arena slot counts alone — no run, no benchmark. It also names any route that
  declares no capacity, whose worst case is unbounded.

Exit codes: `0` ok, `1` run/test failure, `2` Manifest error, `3` determinism
violation (sil check).

A Run does not write over its own stimulus. The runner writes the Recording
(`-o`), the provenance record (`--provenance`) and the failure report in
place. If one of these paths is the same file as the Recording of a Replay
participant, the Run is a Manifest error (exit `2`). The runner compares
files by identity, so a relative path, a symlink or a hard link to the
Replay input also matches. The runner stops before it opens an output, so
the Replay input stays unchanged and the Run writes no Recording, no
provenance record and no failure report.

## Validate a Manifest

`sil-run` stops at the first Manifest error. `sil manifest validate` checks a
Manifest without a Run and lists every error:

```sh
sil manifest validate manifest.json
sil manifest validate manifest.json --json
```

It applies the rules of `sil-run`: keys, types, ranges, references between
Schemas, Channels and Participants, and one publisher for each Channel. It
also reads the files that the Manifest names, and it compares the Channels
and Schemas of a replayed Recording with the Manifest. Paths resolve against
the Manifest directory, as in a Run. A bare Process participant command is looked up on the `PATH` of
the check, and `sil-run` uses its own `PATH`. The check needs only the wheel,
not `sil-run`.

A key must not repeat in one object. `sil-run` stops at the first repeated
key. The check lists every repeated key, and then it stops: it does not check
a Manifest that has a repeated key for other errors. A repeat inside an
earlier definition of a repeated key is not in the list, because the repeat
of the outer key is an error already.

Only a Run finds the Manifest errors that come from the code of a
Participant or from the system: a Native library that does not load, does not
export `sil_participant_init`, or fails its init; a Process participant that
answers `init` with `fail`; a Recording Message that does not decode; an
Arena that the system cannot map; and a missing Clock shim.

`--json` writes the `sil_manifest_validation` report (version 1) to stdout:

- `manifest`: the Manifest path, as given.
- `valid`: `true` or `false`.
- `errors`: one object for each error, with `path` (a JSON Pointer, RFC 6901,
  to the value at fault; `""` is the whole document), `message`, and `hint`
  (a short fix).

The exit codes are `0` valid and `2` not valid, as for `sil-run`.

## Start a Participant

`sil new participant --process NAME` writes a Python Process participant, and
`sil new participant --native NAME` writes a C Native participant. Each comes
with a `manifest.py` script. This script writes a Manifest that runs the
Participant. `NAME` must be a
C identifier. The files go to `./NAME`, or to `--dir DIR`. The command does
not overwrite a file.

```sh
sil new participant --process brake
python3 brake/manifest.py brake/manifest.json
sil manifest validate brake/manifest.json
sil check brake/manifest.json
```

The generated Participant publishes one Message on the Channel `NAME.out` at
each Step. It runs and passes `sil check` with no edits. For a Native
participant, `manifest.py` first compiles the library with `$CC` (default
`cc`) against the headers installed beside `sil-run`. To give a different
include directory, set `CFLAGS=-I<dir>`.

## Reading a Recording

A Recording stores the Schema of each Channel, so it can be decoded without
its Manifest. These read-only commands do that:

| Command | Effect |
| --- | --- |
| `sil recording channels out.mcap [--json]` | list each Channel with its Schema name, Message count and earliest and latest virtual time, and the Manifest hash |
| `sil recording show out.mcap [--channel NAME]... [--from T] [--to T] [--limit N] [--json]` | print the decoded Messages in stored order |
| `sil recording query out.mcap --channel NAME --field FIELD... [--summary] [--where FIELD OP JSON_NUMBER]` | bounded projection, numeric summaries and exact predicate search with a completion report |

The [bounded query contract](recording-queries.md) documents field/array
selection, predicate and crossing semantics, byte and scan budgets, evidence
locators, source hashing, `sil_recording_query` version 1 and exit codes
`0` complete, `2` refused, `3` incomplete, `4` complete scan with limited output.

```sh
sil recording show out.mcap --channel acc.Command --from 2000000000 --to 3000000000
```

`--from` and `--to` are virtual times in nanoseconds and select the half-open
interval [`--from`, `--to`). The MCAP index applies `--channel`, `--from` and
`--to`, so the reader holds one chunk of a long Recording in memory at a time. A Channel that the
Recording does not declare is a usage error (exit `2`), and the error lists the
Channels it declares. An unreadable Recording also exits `2`.

`sil recording channels --json` prints one `sil_recording_channels` report
(version 1): `manifest_hash` (`null` for a Recording no Run wrote, such as one
from `sil recording csv`) and a `channels` list of `channel`, `schema`,
`record`, `source_schema`, `messages`, `first_t_ns` and `last_t_ns`. `record`
is the Channel's [record mode](channels.md#record-modes) (`full`, `digest` or `off`), and
`source_schema` is the Manifest Schema of its payload. For a `digest` Channel,
`schema` is `sil.Sha256Digest` and each Message holds only the SHA-256 of the
payload. `first_t_ns` is the earliest and
`last_t_ns` the latest virtual time of the Channel's Messages, also when the
Recording does not store them in time order. Both are `null` for a Channel
without Messages.

`sil recording show --json` prints one JSON object per line and per Message
(`sil_recording_show` version 1): `channel`, `t_ns` and `fields`, the decoded
fields by name. A `u8` array, such as an OSMP or CAN-frame payload, is a
lowercase hex string. Any other array is a list. A non-finite float is the
string `"NaN"`, `"Infinity"` or `"-Infinity"`, because JSON has no such
numbers.

## Task pages

These pages describe the other tasks of a Run.

| Task | Page |
| --- | --- |
| Record provenance and verify Run inputs | [Provenance side-car](provenance.md) |
| Read the report of a failed Run | [Failure report](failure-report.md) |
| Find the command of a Process participant, stop its descendants, or run an opaque vECU with the Clock shim | [Process participants](process-participants.md) |
| Measure and benchmark Runs and read their HTML reports | [Measuring Runs](measuring.md) |
| Profile CPU time and allocations of a Run | [Profile a Run](profiling.md) |
| Use shared-memory transport, record modes and bounded subscriber routes | [Channels](channels.md) |

## Provenance side-car

This section moved to [Provenance side-car](provenance.md#provenance-side-car).

### Provenance mode

This section moved to [Provenance mode](provenance.md#provenance-mode).

### Schema version 2

This section moved to [Schema version 2](provenance.md#schema-version-2).

### Recording digest

This section moved to [Recording digest](provenance.md#recording-digest).

### Migrate from schema version 1

This section moved to [Migrate from schema version 1](provenance.md#migrate-from-schema-version-1).

### Platform responsibility in external mode

This section moved to [Platform responsibility in external mode](provenance.md#platform-responsibility-in-external-mode).

### Managed-platform example

This section moved to [Managed-platform example](provenance.md#managed-platform-example).

## Failure report

This section moved to [Failure report](failure-report.md#failure-report).

## Process participant command

This section moved to [Process participant command](process-participants.md#process-participant-command).

## Process participant descendants

This section moved to [Process participant descendants](process-participants.md#process-participant-descendants).

## Measure a Run

This section moved to [Measure a Run](measuring.md#measure-a-run).

## Benchmark repeated Runs

This section moved to [Benchmark repeated Runs](measuring.md#benchmark-repeated-runs).

## HTML reports

This section moved to [HTML reports](measuring.md#html-reports).

## What the measurements mean

This section moved to [What the measurements mean](measuring.md#what-the-measurements-mean).

## Profile a Run

This section moved to [Profile a Run](profiling.md#profile-a-run).

### Source scopes

This section moved to [Source scopes](profiling.md#source-scopes).

### Profiling tools

This section moved to [Profiling tools](profiling.md#profiling-tools).

## Virtual clock shim for opaque POSIX vECUs

This section moved to [Virtual clock shim for opaque POSIX vECUs](process-participants.md#virtual-clock-shim-for-opaque-posix-vecus).

### Thread creation diagnostics

This section moved to [Thread creation diagnostics](process-participants.md#thread-creation-diagnostics).

## Shared-memory channel transport

This section moved to [Shared-memory channel transport](channels.md#shared-memory-channel-transport).

## Record modes

This section moved to [Record modes](channels.md#record-modes).

### Declare a record mode

This section moved to [Declare a record mode](channels.md#declare-a-record-mode).

### How a Recording stores each mode

This section moved to [How a Recording stores each mode](channels.md#how-a-recording-stores-each-mode).

### What each tool does with a digest or off Channel

This section moved to [What each tool does with a digest or off Channel](channels.md#what-each-tool-does-with-a-digest-or-off-channel).

### Record modes and the determinism check

This section moved to [Record modes and the determinism check](channels.md#record-modes-and-the-determinism-check).

### Cost

This section moved to [Cost](channels.md#cost).

## Bounded subscriber routes

This section moved to [Bounded subscriber routes](channels.md#bounded-subscriber-routes).
