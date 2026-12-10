# Contract: opt-in Native C source scopes (#360)

Status: **implemented.** This document resolves
[#360](https://github.com/Stevie1704/sil/issues/360). It is the contract of
the implementation tickets #371, #372 and #373 (see
[Decision and tickets](#decision-and-tickets)); the retained Linux evidence
is in [`proofs/source-scopes/evidence/`](../../proofs/source-scopes/evidence/README.md).
The ownership and compatibility decision is
[ADR 0007](../adr/0007-source-owned-native-scope-observer.md).

The [#320 proof](../../proofs/function-tracing/README.md) is the evidence.
This contract does not repeat that proof. It replaces the
[proof's follow-up proposal](../../proofs/function-tracing/proposed-spec.md).

## What a user gets

A source owner marks selected logical C calls in a Native library with a
**source scope**. One opt-in `sil profile` Run captures the entry and return
of each scope, and joins complete calls to the Native Task Activations of
the same Run. For each Activation the user can see:

- the exact count of each scope's calls,
- their entry order and nesting,
- the inclusive elapsed host time of each call, in the instrumented build.

Sampled stacks cannot give these values. A sample weight is an estimate,
and a sampled caller is not a call count. The named first user is the ADAS
reference. Its number of `confirms` calls grows with the number of objects.
For one and eight objects, `check_object`, `confirmed`, `confirms` and
`select_lead` have (2, 1, 1, 1) and (16, 8, 36, 1) calls. #320 counted these
calls exactly, also when the compiler inlined the four functions.

## Scope of the contract

| In scope | Out of scope |
| --- | --- |
| One source-owned Native C library per capture | Process participants, FMUs, prebuilt libraries without source |
| Synchronous calls on the runner thread inside a Native Task Activation | Calls on worker threads: they stay unattributed |
| Ordinary C returns, including early returns | `longjmp`, thread cancellation, C++ exceptions through a scope: detected as unbalanced, never repaired |
| Linux x86-64/glibc, GCC 12 (qualified by #320) | Other platforms and compilers until they are qualified |
| Inclusive elapsed host `CLOCK_MONOTONIC` time | CPU time, instruction trace, target ECU timing, WCET |
| Scopes that the source owner writes and maintains | Automatic or regular-expression rewriting of user code, XRay, compiler-inserted instrumentation |

## Source API

An optional, separately installed header `include/sil/source_scope.h` and
an observer library `libsil_source_scope.so.1`. Neither is part of
`sil_api_v1`. A Native library that does not include the header is not
affected.

```c
#include <sil/source_scope.h>

static int confirms(const object *radar, const object *camera) {
  SIL_SOURCE_SCOPE(3, "confirms");
  if (!camera->valid) return 0;        /* early return: a return event */
  return near(radar, camera);
}
```

- `SIL_SOURCE_SCOPE(id, name)` declares one scope in the current block. The
  scope begins at the declaration and ends when the block exits through an
  ordinary C return or the end of the block. Use it once per block.
- `id` is a constant integer in [1, 65535]. 0 is reserved. The source owner
  chooses the IDs and keeps them stable across the builds that they compare.
- `name` is a string literal of at most 63 bytes. `__FILE__` must be at
  most 179 bytes. A longer value is a compile error.
- One scope ID can have more than one site, for example in two blocks or
  in a header that more than one translation unit includes. All sites of an
  ID must have the same name. Sites with the same ID and different names
  are a conflicting duplicate.
- Without the macro `SIL_SOURCE_SCOPES` defined to 1, the macro expands to
  compile-time checks only: no code, no data, no symbol and no link
  dependency. This is the **opt-out** and the default. Debug-line caveat:
  with `-g`, GCC writes a line-table statement marker for each scope line,
  so `.debug_line`, and with it the build ID, can differ from a build
  without the scope lines. An empty expansion does not prevent this. With
  `-gno-statement-frontiers` or without `-g`, the bytes are the same.

With `SIL_SOURCE_SCOPES=1`, each use expands to:

1. One 256-byte record in the ELF section `sil_source_scopes`:
   `{u32 magic "SSC1", u16 version 1, u16 id, u32 line, char name[64],
   char file[180]}`: 4 + 2 + 2 + 4 + 64 + 180 = 256 bytes, little-endian,
   zero-padded, with no pointers and no relocations. This is the **scope
   map**. It is in the bytes of the
   instrumented library, so it cannot belong to a different build.
2. A local guard with the GCC `cleanup` attribute. Its initializer calls
   `sil_source_scope_v1_enter(id)`; its cleanup calls
   `sil_source_scope_v1_return(&guard)`.

The instrumented library links `libsil_source_scope.so.1` (`DT_NEEDED`).
The observer exports only `sil_source_scope_v1_*` symbols. A future
incompatible observer uses a new soname and a new symbol prefix.

### Observer states

| State | When | Cost in a scope |
| --- | --- | --- |
| dormant | No capture session, or the process is not the session's runner (for example, a Process participant that loads the library) | One relaxed atomic load and one branch. No clock read, no event, no file. |
| active | `sil profile --collector scopes` started this runner | One direct `clock_gettime(CLOCK_MONOTONIC)` system call, one try-lock and one 16-byte store into the mapped file |
| stopped | The buffer is full, or the observer is finalized | One relaxed atomic load and a loss counter increment |

The observer becomes active only when the environment variable
`SIL_SOURCE_SCOPE_SESSION` is set and its `pid` value equals `getpid()`.
`sil-diagnostics-launcher` adds its own PID to that value before it execs
`sil-run-diagnostics`, so only the runner itself matches. A child process
inherits the variable but has another PID and stays dormant.

The session names an open descriptor of `scopes/events.bin`. The command
made and preallocated that file before the Run. At start, the runner marks
each descriptor that it inherits above stderr `FD_CLOEXEC`, and thus this
one. A Process participant never holds it, also when no scoped library
activates. At the first enter, the active observer checks the file's size
and header. It sets `FD_CLOEXEC` on the descriptor again, which is now
redundant. Then it maps the whole file once, shared and prefaulted
(`MAP_SHARED | MAP_POPULATE`), and reads the clock bracket. If a check,
the mapping or a clock read of the bracket fails, it stays dormant and,
when it can, sets the header state to `unavailable`. Records
and counters are memory stores into this mapping. The kernel keeps them in
the file also when the runner is killed.

A scope never allocates, calls a file system function, retries or waits. A contended try-lock
or a full buffer increments `dropped_contended` or `dropped_full`. There is
no overwrite.

### Ordinary runs

- `sil-run` and the kernel sources contain no `sil_source_scope` symbol,
  hook or branch. ADR 0004 applies without change.
- An instrumented library under `sil run`, `sil-run`, `sil diagnostics` or
  another `sil profile` collector is dormant. It writes no file. It is still
  a different build: its code, inlining and timing can differ from the
  uninstrumented build.

## Capture command

```sh
sil profile MANIFEST --out DIR --collector scopes --participant NAME
    [--original-library PATH] [--max-scope-records N]
    [-o RECORDING | --no-recording] [--provenance PATH]
    [--provenance-mode full|external]
    [--participant-timeout-ms N] [--max-protocol-line-bytes N]
    [--max-step-output-messages N] [--max-step-inline-payload-bytes N]
    [--max-activation-bytes N]
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--collector scopes` | required | Source-scope capture. It needs no perf. |
| `--participant NAME` | required | The Native participant whose library has the `sil_source_scopes` section. |
| `--original-library PATH` | none | The uninstrumented build of the same library. Its SHA-256 and build ID are recorded for comparison. It is never loaded. |
| `--max-scope-records N` | 65536 | Observer buffer, in 16-byte records. Range [1, 262144]: at most 4 MiB. |
| `--max-activation-bytes N` | 67108864 | As `--activations` of the CPU collector. The scopes collector always records Activation observations. |
| other options | as the CPU collector | Passed to the runner unchanged and recorded. |

`--frequency-hz`, `--stack-bytes`, `--modules-from`, `--activations`,
`--runner`, `--max-capture-bytes` and `--symbolization-timeout-s` are usage
errors with `--collector scopes`.

### Lifecycle

1. **Preflight.** The output paths are checked as for the other
   collectors. `NAME` must be a Native participant. Its library must be a
   readable ELF file with a GNU build ID, a valid `sil_source_scopes`
   section and `libsil_source_scope.so.1` in `DT_NEEDED`. The command
   extracts the scope map in memory and records the library's path, build
   ID and SHA-256. A failure of these checks exits 2. The host must be
   Linux x86-64/glibc; on another host the command exits 1, as a host
   preflight failure of the other collectors. No preflight failure makes
   `DIR`. After preflight, the command makes `DIR` and writes
   `DIR/scopes/map.json` first. A failure to write it exits 1 and leaves
   `DIR` as found, without a `scopes.json`.
2. **Raw file and session.** The command makes a fresh capture ID (UUID
   version 4). It creates `scopes/events.bin` (`O_CREAT | O_EXCL |
   O_NOFOLLOW`), allocates its full size with `posix_fallocate` and writes
   the header in state `created`. A failure exits 1 before the Run. It sets
   `SIL_SOURCE_SCOPE_SESSION` with the capture ID, the capacity and the
   descriptor number, and keeps the descriptor open for the launcher. The
   launcher adds `pid`.
3. **Run.** It starts the launcher and `sil-run-diagnostics` with
   `--activation-observations`, as the CPU collector does with
   `--activations`. The Manifest bytes, Participant commands and working
   directory do not change. The environment of the runner, and of each
   process it starts, gets one more variable: `SIL_SOURCE_SCOPE_SESSION`.
   Only the runner's PID matches it.
4. **Finalization.** When the instrumented library is unloaded, or at
   process exit if that is first, the observer stops and stores the state
   `finalized` in the header. This is one memory store: finalization does
   no file I/O and cannot block the runner's shutdown or Recording close.
   The command adds no timeout to the Run.
5. **Decode.** After the runner exits, the command reads the raw file. It checks identities, then writes `scopes/calls.json` and,
   last, `scopes.json` through a temporary sibling and a hard link. It
   prints the summary.

SIGINT, SIGTERM and SIGHUP go to the whole session, as for the CPU
collector. A runner that ends by signal or SIGKILL leaves the header in
state `active` or `created`, not `finalized`. The capture is then `failed`
with `raw_incomplete`; the kept records stay in the file as evidence. A
killed runner can also leave a file without the start of its contract: a
Recording without the MCAP magic, or an observation stream without its
header line. `scopes.json` lists such a file in `missing` with reason
`not_written`, not in `artifacts`.

## Files

| Path | Contract | Written by |
| --- | --- | --- |
| `scopes.json` | `sil_source_scope_report` v1. Written last. | command |
| `run.diagnostics.json` | `sil_run_diagnostics` v1, unchanged | runner |
| `activation/observations.jsonl` | `sil_activation_observations` 1, unchanged ([contract](../profile-report.md#observation-stream-activationobservationsjsonl)) | runner |
| `scopes/map.json` | `sil_source_scope_map` v1 | command, after preflight |
| `scopes/events.bin` | raw header and records, version 1 | command creates it; observer fills it |
| `scopes/calls.json` | `sil_source_scope_calls` v1 | command |
| `run.mcap` | the Recording, unchanged | runner |

In `scopes.json`, `artifacts` and `missing` name each file by its role:

| Role | Path |
| --- | --- |
| `scope_map` | `scopes/map.json` |
| `scope_events` | `scopes/events.bin` |
| `scope_calls` | `scopes/calls.json` |
| `activation_observations` | `activation/observations.jsonl` |
| `diagnostics_report` | `run.diagnostics.json` |
| `recording` | `run.mcap`, or the `-o` path when it is in `DIR` |

The command writes no `profile.json`. The `sil_profile_report` v1 contract,
its capture kinds and its field meanings do not change.

Host times are decimal strings of host `CLOCK_MONOTONIC` nanoseconds, as in
the observation stream. `virtual_time_ns` is an integer.

### `scopes/events.bin`

A 256-byte header, then `capacity` records of 16 bytes. The file size is
`256 + 16 × capacity` from creation. Records after `records` are zero. All
integers are little-endian.

| Offset | Size | Field |
| ---: | ---: | --- |
| 0 | 8 | magic `SILSCOPE` |
| 8 | 2 | version, 1 |
| 10 | 2 | header size, 256 |
| 12 | 2 | record size, 16 |
| 14 | 2 | state: 0 `created`, 1 `active`, 2 `finalized`, 3 `unavailable` |
| 16 | 16 | capture ID (UUID bytes) |
| 32 | 4 | PID of the active runner (0 before activation) |
| 36 | 4 | flags, 0 |
| 40 | 8 | capacity in records |
| 48 | 8 | records: kept records |
| 56 | 8 | `dropped_full` |
| 64 | 8 | `dropped_contended` |
| 72 | 8 | `clock_errors`: failed clock reads; their events are dropped |
| 80 | 24 | clock bracket: a direct system call, libc `clock_gettime(CLOCK_MONOTONIC)`, a direct system call, read once at activation |
| 104 | 16 | PID namespace `device`, `inode` (`/proc/self/ns/pid`) |
| 120 | 1 | build ID length |
| 121 | 40 | GNU build ID of the library that registered the scopes, read from its loaded program headers; zero-padded |
| 161 | 95 | reserved, 0 |

The command writes offsets 0–47 and the zero fields before the Run. The
observer writes only the state, PID and offsets 48 and later. It writes a
record, then increments `records` with release order, so `records` never
counts a partial record. A state other than 0–3 is invalid.

Record: `u64 monotonic_ns, u32 tid, u16 scope_id, u8 edge, u8 reserved`.
Edge 0 is entry; edge 1 is return. Records are in append order. Times are
in order per thread, not across threads.

### `scopes/map.json`: `sil_source_scope_map` v1

`library` (`path`, `build_id`, `sha256`), `original` (`path`, `build_id`,
`sha256` of `--original-library`, or null) and `scopes`: one `{id, name,
sites}` per scope ID, sorted by `id`. `sites` lists each distinct `{file,
line}` of that ID, sorted by file, then line.

### `scopes/calls.json`: `sil_source_scope_calls` v1

| Member | Content |
| --- | --- |
| `sil_source_scope_calls`, `capture_id`, `participant` | Version 1, the session, the selected participant |
| `status`, `problems` | `complete` with `[]`, or `partial` with the capture problems below |
| `totals` | `entries`, `returns`, `paired_calls`, `attributed_calls`, `withheld_calls`, `unattributed` |
| `activations` | The record of every kept Native Task Activation of the participant, in stream order (below) |
| `unattributed` | `reasons` (count per reason), `rows` (at most 1,000, in entry order), `rows_remainder` |

An activation has the observation members (`participant`, `task`, `index`,
`virtual_time_ns`, `begin_ns`, `end_ns`, `outcome`) and `status`, `reason`,
`withheld_calls`, `calls`, `counts`.

- `exact`: `reason` is null. `calls` lists every contained call in entry
  order: `scope`, `depth` (0 at the outermost scope in the Activation),
  `parent` (index in `calls`, or null), `entry_ns`, `return_ns`,
  `elapsed_ns`. `counts` maps each scope ID to its number of calls.
- `unavailable`: `calls` is `[]`, `counts` is null and `withheld_calls`
  counts the paired calls that it contains. `reason` is the first that
  applies of `observations_incomplete`, `events_lost`, `not_completed`,
  `unbalanced_scopes` and `crossing_call`.

An unattributed row has `scope`, `tid`, `entry_ns`, `return_ns` and
`reason`. An unpaired entry has `return_ns` null; an unpaired return has
`entry_ns` null.

The totals reconcile: `attributed_calls + withheld_calls` plus the paired
unattributed rows is `paired_calls`. `entries - paired_calls` rows have no
return and `returns - paired_calls` rows have no entry.

### `scopes.json`: `sil_source_scope_report` v1

| Member | Content |
| --- | --- |
| `producer` | `name` (`sil profile`), `sil_version` |
| `configuration` | Manifest path and SHA-256, participant, capacity, guards, provenance mode |
| `run` | As `sil_profile_report` v1 `run`: exit code, signal, first failure. Independent of the capture. |
| `capture` | `status` (`complete`, `partial`, `failed`, `interrupted`), `reasons`, `capture_id`, loss counters, `records` |
| `identities` | `instrumented` and `original`: `{path, build_id, sha256}` of each library, `original` null without `--original-library`; `observer_version`: the soname, symbol version and raw file version of the observer (`libsil_source_scope.so.1 sil_source_scope_v1 raw 1`); `compiler`: the compiler identity from the library's `.comment` section |
| `artifacts` | `{role, path, bytes, sha256}` of each existing file in the table above except `scopes.json` itself; `path` relative to `DIR`. The Recording is an artifact only when it is in `DIR`, as in the [profile contract](../profile-report.md#no-recording-digest-handoff). |
| `missing` | `{role, path, reason}` of each expected file that does not exist: `not_requested` (for example `--no-recording`) or `not_written` (for example `calls.json` after a failed decode) |
| `summary` | Per Task: Activations, exact, unavailable by reason; per scope: total attributed calls, and min/median/max calls per exact Activation |
| `limitations` | The fixed list in [Presentation](#presentation) |

## Join and pairing

Pairing is per thread, with one stack. An entry pushes. A return pops when
the top of the stack has the same scope ID. When it does not, the frames
above the nearest frame with the same ID are `missing_return`, and that
frame pairs. With no such frame, the return is `missing_entry`. Entries
left at the end are `missing_return`. Recursion is nesting of the same ID.
No return is made up for a missing one, and a missing return has no
duration.

A paired call belongs to Activation A when all of these are true:

- Its thread is the runner thread: `runner_tid`, and A's `tid`.
- A is an Activation of the selected participant, of kind `native_task`.
- `begin_ns <= entry_ns < end_ns` and `begin_ns <= return_ns < end_ns`.

Intervals are half open: an event at the next Activation's `begin_ns`
belongs to that Activation.

| Call | Result |
| --- | --- |
| Inside a completed Activation; no problem in that Activation | Listed in `calls` |
| Inside a `failed` or `interrupted` Activation | Activation `not_completed`, call withheld |
| Inside an Activation that has an unpaired event | Activation `unbalanced_scopes`, call withheld; the unpaired event is a row |
| Entry and return in different intervals, or one outside every interval | Row `crossing_interval`; the Activations with an endpoint are `crossing_call` |
| On another thread | Row `worker_thread` |
| Runner thread, inside an Activation or Process Step of another participant | Row `other_participant` |
| Runner thread, outside every Activation and Process Step (setup, shutdown, library constructors) | Row `outside_activations` |
| After the last kept record of a cut observation stream | Row `observations_incomplete`; later Activations are missing |

Any lost event (`dropped_full`, `dropped_contended`, `clock_errors`) makes
every Activation `events_lost` and the capture `partial`. A cut
observation stream makes the capture `partial` with
`observations_incomplete`. Without loss, counts and order are exact for an
`exact` Activation.

### Identity checks

These checks fail the decode before any file is written. The capture is
`failed` with the reason in parentheses.

- The header has the known magic, version, sizes and a valid state; the
  file size is `256 + 16 × capacity`; `records <= capacity`; every kept
  record has a valid edge, reserved 0 and a scope ID in the map
  (`raw_invalid`).
- The state is `finalized` or `created`. `created` means that no scope
  ran in the runner, and gives zero records. `active` means that the
  runner did not finalize (`raw_incomplete`). `unavailable` is
  `observer_unavailable`.
- The capture ID is the session's, and PID and PID namespace equal the
  observation header's `runner_pid` and `pid_namespace`
  (`capture_mismatch`).
- The header's build ID equals the map's build ID, and the
  library file at the map's path has the same SHA-256 after the Run as at
  preflight (`identity_mismatch`). A path alone never identifies a build.
- The observation stream's `clock` is `host_monotonic` and the bracket is
  in non-decreasing order (`clock_unverified`).
- The scope map has no conflicting duplicates and at most 4,096 sites
  (`map_invalid`; normally a preflight error).
- In `sil profile render`: each file in `artifacts` has its recorded size
  and SHA-256, and a known contract version, before any output (exit 2).
  A file in `missing` is not read; its view shows it as unavailable.

## Run and capture outcomes

The Run outcome and the capture outcome are separate. A capture failure never
replaces a Run failure.

| Situation | Exit code | `scopes.json` |
| --- | --- | --- |
| Invalid option, output path exists or is an alias, participant not Native, library not instrumented | 2 | not written, `DIR` not made |
| Not Linux x86-64/glibc (host preflight) | 1 | not written, `DIR` not made |
| `sil-run-diagnostics` or the launcher is not on `PATH` | 127 | not written |
| The Run failed (exit code N) | N | written, capture status as found |
| The runner ended by signal N | 128+N | written, capture `failed` (`raw_incomplete`) |
| `events.bin` cannot be created or allocated | 1 | not written; the Run does not start |
| The Run succeeded, capture `complete` | 0 | written |
| The Run succeeded, capture `partial`, `failed` or `interrupted` | 1 | written |
| The Run succeeded, `scopes.json` cannot be written | 1 | not written |
| Hard crash or SIGKILL of the command | signal status | not written; raw files can remain |

Capture reasons: `events_lost`, `observations_incomplete`,
`unbalanced_scopes` (`partial`); `observer_unavailable`, `raw_incomplete`,
`raw_invalid`, `capture_mismatch`, `identity_mismatch`, `clock_unverified`,
`map_invalid`, `normalized_limit` (`failed`); `interrupted`. A capture
with zero scope events is `complete`. It does not prove that no scope ran in a
dormant process.

## Resource and failure budgets

| Resource | Budget | At the limit |
| --- | --- | --- |
| Raw file | 256 B + 16 B × `--max-scope-records`; 1 MiB by default, 4 MiB at most; allocated before the Run, never grows | `dropped_full`; the Run continues |
| Work in a scope | Dormant: 1 atomic load. Active: 1 clock system call, 1 try-lock, 1 store into prefaulted memory. No allocation, file system call, retry or wait | `dropped_contended` on contention |
| Finalization | One memory store; no file I/O and no timeout | — |
| Scope map | At most 4,096 sites of 256 B (1 MiB section); `map.json` at most 2 MiB | preflight exit 2 |
| Observation stream | `--max-activation-bytes`, 64 MiB by default, existing policy; a full disk ends the stream | `observations_incomplete`; a disk full before the stream's header line leaves no `runner_pid` to compare, so the capture is `failed` with `capture_mismatch` |
| `calls.json` | Bounded by the records: at most 131,072 calls; at most 256 MiB | capture `failed`, `normalized_limit`; raw files stay |
| Unattributed rows | 1,000, then counts only | `rows_remainder` |
| `scopes.json` | At most 1 MiB | — |
| Free space | Before the Run, the command warns on stderr when the raw file, the observation limit and the existing 8 MiB reserve exceed the free space of `DIR`, as the CPU collector does | — |
| Offline inputs | 256 MiB per file, the existing render limit of `sil profile` | exit 2 |

Disk growth of `DIR` excluding the Recording and `run.diagnostics.json`
is at most 4 MiB raw + the observation limit + `calls.json` + 3 MiB maps
and summaries. A store into a mapped page can wait when the kernel writes
dirty pages back; the observer makes no hard real-time promise. No reader
or pipe can apply backpressure to an Activation.

## Presentation

```sh
sil profile render DIR/scopes.json [--html OUTPUT.html]
    [--participant NAME] [--task NAME] [--activation-index N]
    [--from T] [--to T]
```

`sil profile render` selects the contract by the document's top-level
version member. It reads `scopes.json` and the files that its `artifacts`
list names, and verifies them first ([Identity checks](#identity-checks)). The selection options have the same rules as for
`profile.json` ([Activation outliers](../profile-report.md#activation-outliers-and-offline-selection)).
`sil profile diff` rejects `scopes.json` with exit 2.

- Terminal: statuses, identities, loss, per-Task exact and unavailable
  counts, and the per-scope count table. With an exact Activation selected:
  the calls in entry order, indented by depth, at most 500 rows with a
  remainder.
- HTML: the same views, offline, with the existing bounds, keyboard
  operation, themes and escaping. An unavailable Activation shows its
  reason and withheld count, never partial counts.

Every view states these limitations:

- Durations are inclusive elapsed host time of the **instrumented** build.
  They include observer cost, waiting and preemption. Nested durations
  overlap and must not be added. No observer cost is subtracted.
- The instrumented build can inline and optimize differently from the
  original build. Both identities are shown; durations do not transfer to
  the original build.
- Counts are exact only for `exact` Activations of a capture without loss.
- No CPU time, instruction trace, target ECU timing or WCET.

## Evidence reused from #320

The [retained #320 evidence](../../proofs/function-tracing/evidence/README.md)
from [Linux run 39466725936](https://github.com/Stevie1704/sil/actions/runs/39466725936)
already shows:

| Property | #320 result |
| --- | --- |
| Exact counts and entry order | (2, 1, 1, 1) and (16, 8, 36, 1) in all 40 joined Activations of each capture; 2,640 events, no loss |
| Inlined logical calls | All four functions inlined by GCC 12 with and without scopes; their scopes still recorded |
| Half-open join | Every joined event inside an actual runner observation; same PID, TID and clock |
| Loss | A seven-record buffer kept 112 bytes, counted 2,633 dropped events and gave no exact attribution |
| Recording equality | All 19 Runs had the same Recording SHA-256 |
| Perturbation | Median Activation 1,951.5 → 5,645.5 ns (one object), 7,160.5 → 50,795.5 ns (eight objects) |

These results do not need to be repeated. They used a proof-only observer
and copied sources, so the implementation must show the same counts and
order with the supported header and observer.

## Remaining qualification matrix

Each row needs Linux x86-64/glibc evidence (GitHub Actions `ubuntu-24.04`,
pinned GCC 12) unless it says offline. Expected values are independent of
the implementation: worked examples or a counted fixture.

| ID | Case | Expected | Ticket |
| --- | --- | --- | --- |
| Q1 | ADAS one/eight objects with the supported header | #320's counts and order | API/lifecycle |
| Q2 | Recursive scope, depth 3 | 3 nested calls, depths 0–2 | API/lifecycle, decoding |
| Q3 | Early return from a nested scope | A return event for each path | API/lifecycle |
| Q4 | Two Native Tasks at the same Virtual time | Calls go to their own Activation | API/lifecycle |
| Q5 | `longjmp` out of two nested scopes | `unbalanced_scopes`; 2 `missing_return` rows | API/lifecycle |
| Q6 | C++ exception through a scope (C++ caller of the C library) | Unbalanced; no synthesized return | API/lifecycle |
| Q7 | Scope on a worker thread | `worker_thread` rows; Activation exact | API/lifecycle |
| Q8 | Failed and interrupted Activations | `not_completed`, calls withheld | API/lifecycle |
| Q9 | Buffer of 7 records; forced contention | `events_lost`, `partial`, equal Recording | API/lifecycle |
| Q10 | Wrong raw-file size or header; `mmap` failure | `observer_unavailable`; Run outcome unchanged | API/lifecycle |
| Q11 | Rebuilt library at the same path; changed bytes after preflight | `identity_mismatch` before output | decoding |
| Q12 | Duplicate ID with another name; missing section; missing `DT_NEEDED` | exit 2 before `DIR` | decoding |
| Q13 | Output file exists; `posix_fallocate` fails; corrupt header | exit 2 / exit 1 before the Run / `raw_invalid`; nothing replaced | API/lifecycle |
| Q14 | SIGKILL of the runner; SIGINT of the command | 137 and `raw_incomplete` with kept records / `interrupted`; Run outcome retained | API/lifecycle |
| Q15 | Library unloaded before the observation `end` line and the Recording close | State `finalized` without file I/O; shutdown phase and Recording unchanged | API/lifecycle |
| Q16 | Full file system during the Run | Raw records kept (preallocated); `observations_incomplete` if the stream is cut; Run continues | API/lifecycle |
| Q17 | Instrumented library under `sil run`, `sil-run`, a CPU profile and as a Process participant | Dormant: no file; equal Recordings and exit codes | API/lifecycle |
| Q18 | `sil-run` binary and kernel sources | No `sil_source_scope` symbol or include. `tests/test_source_scope_contract.py` checks the sources offline and the `sil-run` binary on Linux | API/lifecycle |
| Q19 | Build without `SIL_SOURCE_SCOPES` | Same code, data, symbols and dynamic section as without the header calls; no `DT_NEEDED`. With `-g`, only `.debug_line` and the build ID can differ (debug-line caveat in [Source API](#source-api)) | API/lifecycle |
| Q20 | Original and instrumented builds | Both identities retained; inline decisions of both builds retained | API/lifecycle |
| Q21 | Ordinary versus capture Runs, generous Response deadlines, 3 repeats | Byte-identical Recordings and equal outcomes; elapsed and storage retained without a threshold | API/lifecycle |
| Q22 | Fixtures in `tests/fixtures/source_scopes/` (offline) | The map extractor reproduces `map.json` from `scope-section.bin`; the decoder output equals each `expected.json` | decoding |
| Q23 | Malicious names, large integers, 1,000+ unattributed rows, maximum `calls.json` (offline) | Escaped, bounded, remainder shown | decoding, presentation |
| Q24 | Render and HTML of all fixture cases (offline) | Exact and unavailable Activations, limitations shown | presentation |

The fixtures in [`tests/fixtures/source_scopes/`](../../tests/fixtures/source_scopes/)
are worked examples of the decoder's input and output. `scope-section.bin`
pins the 256-byte site record, with one duplicate site and one ID with two
sites. They cover nesting,
an early return, the half-open boundary, recursion, every unattributed
reason except `missing_entry` and `observations_incomplete`, the
`not_completed`, `unbalanced_scopes`, `crossing_call` and `events_lost`
Activations, and an identity mismatch.
`tests/test_source_scope_contract.py` keeps them consistent with this
contract.

## Decision and tickets

**Build, gated.** The named benefit is exact per-Activation call counts and
order for source-owned Native C code, which sampling cannot give. The
constraints above stay: one source-owned Native C library, synchronous
runner-thread calls, Linux x86-64/glibc, GCC 12, instrumented-build
durations only.

The work is split into three tickets against this contract:

- [#372](https://github.com/Stevie1704/sil/issues/372) API and capture lifecycle: header, observer, launcher session,
  `--collector scopes`, the preallocated raw file and Q1–Q10, Q13–Q21.
- [#371](https://github.com/Stevie1704/sil/issues/371) Decoding: map extraction, identity checks, pairing, join,
  `calls.json`, `scopes.json` and Q2, Q11, Q12, Q22, Q23.
- [#373](https://github.com/Stevie1704/sil/issues/373) Presentation: `sil profile render` for `scopes.json` and Q23, Q24.

Decoding has no dependency. API/lifecycle uses the decoder's map
extraction. Presentation needs decoding. Nothing ships until its ticket's
matrix rows pass. A change to this contract needs a review of ADR 0007.
