# Profile a Run

[Documentation index](README.md) · [Running simulations](running.md)

`sil profile` captures one profile of one fresh Run of the diagnostics
runner: CPU samples with Linux perf, or the allocations of one process with
Heaptrack. [docs/profile-report.md](profile-report.md) is the contract of the
command, its exit codes and the `sil_profile_report` (version 1) that it
writes. Use it after diagnostics show which Task or Process Step is
expensive.

```sh
sil profile manifest.json --out prof --collector cpu --activations \
  --modules-from model.fmu
sil profile manifest.json --out heap --collector heap --runner
sil profile manifest.json --out heap-fmu --collector heap --participant fmu
sil profile render prof/profile.json --html prof.html
```

- **Host.** Linux x86-64/glibc for the CPU collector (perf). The heap collector
  (Heaptrack) also runs on Linux arm64/glibc. SiL does not ship perf or Heaptrack:
  install them on the host or in the image (see [Profiling tools](#profiling-tools)).
  Without a tool or a permission, the command stops before any Participant
  starts (exit `1`) and says what is missing. It never changes a host
  setting.
- **One Run, one collector.** No repeat, retry or fallback to another event
  or collector. `--out DIR` must not exist; its parent must exist.
- **The Run does not change.** The Manifest bytes, its hash, the working
  directory, the Participant commands, arguments and environment and the
  Clock shim stay as for `sil run`. The Recording is that of `sil run` for a
  deterministic Run with generous response deadlines. A collector adds work,
  so a Run that only just meets `--participant-timeout-ms` can miss it.
- **CPU scope** (`--collector cpu`): the runner and all its descendants.
  `--activations` relates each sample to a Native activation, a Process Step
  window, a lifecycle phase or Replay work, or says why it is unattributed.
  An FMU archive that the FMI Importer extracts into the Run directory needs
  `--modules-from ARCHIVE` for function names.
- **Heap scope** (`--collector heap`): `--runner` (all Native participants
  together) or `--participant NAME` (one unshimmed Process participant or
  FMU group). A Native participant by name and a Process participant with
  `shim: true` are rejected (exit `2`). There is no per-Step allocation
  history.
- **Limits.** `--max-capture-bytes` (1 GiB for CPU, 256 MiB for heap) and
  `--max-activation-bytes` (64 MiB) stop the capture, not the Run: the
  profile is `partial` and the exit is `1` after a successful Run.
- **Run first, capture second.** A failed Run keeps its own exit code; a
  capture problem after a successful Run gives exit `1`. `profile.json`
  states both outcomes separately.
- **Offline report.** `sil profile render` needs only `profile.json` and the
  normalized files it names (`cpu/samples.json`, with `--activations` also
  `activation/correlation.json`; heap: `heap/allocations.json`). Copy them to
  another host: it needs no perf, no Heaptrack, no profiled binary and no
  network. CPU reports include a searchable, zoomable flame graph; with
  `--activations`, a timeline and per-Task drill-downs. Selecting an interval
  filters its samples. Host and Virtual time stay exact; incomplete
  observation regions, zero-sample Activations and unlisted remainders remain
  visible. Execution context and window association stay separate.
- **Compare saved profiles.** `sil profile diff BASE/profile.json
  NEW/profile.json --html diff.html` compares the same collector: CPU self
  and inclusive shares with both denominators (per Task only with complete
  correlations on both sides), or heap site allocation metrics. It shows
  both identities and warns about differences. CPU tables include BASE/NEW
  estimated sampled weights and signed changes, so uniform growth remains
  visible with unchanged shares. Optionally pass paired `--base-benchmark`
  and `--new-benchmark` summary paths for separate repeated Run/phase
  distributions and per-Run Task percentiles; these experiments are not joined
  to the profiled Runs and percentiles are never pooled. One Run each gives no
  significance verdict; small changes may be sampling noise. It uses the
  same portable files as `render`. Exit `0`: rendered; `1`: output write
  failed; `2`: invalid/missing evidence, mismatched collectors or output
  collision. See [Profile diff](profile-report.md#profile-diff).
- **Sensitive data.** `cpu/perf.data` holds copies of user stacks. Share it
  only as you would share a core dump. The normalized files and the HTML
  page hold no stack bytes, environment variable or Message payload.

A sample is an estimate of on-CPU time, not a function duration or a call
count. Zero samples is not evidence of zero CPU use. An allocation that is
outstanding at capture end is not a leak verdict. A profile describes this
host build, not a target ECU or a worst-case execution time.

For a retained Activation outlier, render an exact offline selection:

```sh
sil profile render prof/profile.json --participant controller --task tick \
  --activation-index 610 --diagnostics prof/run.diagnostics.json --html selected.html
```

Task requires Participant; an exact nonnegative index requires both. Instead
of an index, use exact Virtual-time nanoseconds `--from T --to T` for a
half-open interval. The paged Activation navigator reaches later intervals
and Tasks; use offline selection when interactive data exceeds its cap.
Diagnostics is optional and must match this profile's artifact digest and Run
identity. Retained completed-interval durations and full diagnostics
percentiles have different measurement scopes. The editable bounded
Recording-query recipe requires explicit Channel, fields and publication-time
bounds, plus verification of the expected Recording digest against the query
report. It does not identify a causal Message from equal Virtual time. See
[Activation outliers](profile-report.md#activation-outliers-and-offline-selection).

## Source scopes

A source owner can mark selected logical C calls in a Native library with
`SIL_SOURCE_SCOPE(id, name)` from `include/sil/source_scope.h`, build it
with `-DSIL_SOURCE_SCOPES=1` and link `-lsil_source_scope`. One capture
gives the exact count, entry order, nesting and inclusive elapsed host time
of these calls in each Native Task Activation. A sample cannot give these.
[docs/proposals/native-source-scopes.md](proposals/native-source-scopes.md)
is the contract.

The native development archive includes the header, the link library
`lib/libsil_source_scope.so` and its runtime library
`lib/libsil_source_scope.so.1`. When building against an extracted archive,
pass `-I<PREFIX>/include -L<PREFIX>/lib -Wl,-rpath,<PREFIX>/lib` along with
`-lsil_source_scope`, using the absolute installation prefix. The runtime
image includes the versioned observer on its loader search path; mount your
instrumented Participant library and Manifest as usual.

```sh
sil profile manifest.json --out scopes --collector scopes \
  --participant controller --original-library build-plain/libcontroller.so
sil profile render scopes/scopes.json
sil profile render scopes/scopes.json --html scopes.html \
  --participant controller --task tick --activation-index 3
```

- **Host.** Linux x86-64/glibc, GCC 12. It needs no perf. Without
  `SIL_SOURCE_SCOPES=1`, the library has no scope code; in every other Run
  the observer is dormant and writes no file.
- **Options.** `--participant NAME` (required) is the Native participant
  with the instrumented library. `--original-library` records the identity
  of the uninstrumented build; it is never loaded. `--max-scope-records N`
  (65536, at most 262144) sets the preallocated buffer. Activation
  observations are always on; `--max-activation-bytes` bounds them.
  Options of the other collectors are usage errors (exit `2`).
- **Outcome.** `scopes.json` states the Run and the capture separately, as
  `profile.json` does. A capture with lost events, an unbalanced scope or a
  cut observation stream is `partial`; an Activation with such a problem is
  `unavailable` and shows its reason, never partial counts.
- **Offline report.** `sil profile render DIR/scopes.json` checks every file
  that `scopes.json` lists, then shows the statuses, identities, loss, the
  per-Task exact and unavailable counts and the per-scope count table. With
  one exact Activation selected, it lists its calls in entry order. `--html`
  writes the same views as one offline page. `sil profile diff` rejects
  `scopes.json`.

Durations are inclusive host time of the instrumented build, observer cost
included. They do not transfer to the original build.

## Profiling tools

| Tool | Qualified versions | Install | Permission |
| --- | --- | --- | --- |
| perf | 6.1.176 (Debian bookworm `linux-perf`), 6.17.13 (Ubuntu 24.04 `linux-tools-$(uname -r)`) | the package of the running kernel | `cpu-clock:u` needs `kernel.perf_event_paranoid` 2 or less for an unprivileged user, or `CAP_PERFMON`. No hardware counter is used. |
| Heaptrack | 1.4.0 (Debian bookworm), 1.5.0 (Ubuntu 24.04) | the distribution package `heaptrack` | none |

`sil profile` does not change `perf_event_paranoid`. Ubuntu sets it to 4; to
allow an unprivileged user, the host owner can set the upstream default 2
(`sudo sysctl -w kernel.perf_event_paranoid=2`). In a container, give
`CAP_PERFMON` to perf and the container instead: see
[docs/container.md](container.md#profile-in-a-container). That needs no host
change.
