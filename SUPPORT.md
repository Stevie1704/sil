# Support statement

What SiL supports, what it does not, and how far its guarantee reaches. Read
this before you build a process on top of SiL.

## Not safety-qualified

**SiL is not safety-qualified. It supplies no safety case, no tool
qualification evidence, and no tool confidence argument.**

It has no ISO 26262 tool classification, no tool qualification report, no
certification by any body, and no qualification plan. Nothing in this
repository may be cited as qualification evidence for a safety-related
development process.

SiL is a regression-testing tool. A test that passes under SiL says that the
Participants behaved as the test asserted, on that machine class, with those
artifacts. It says nothing about the safety of the vECU it ran, and a
determinism check is not a verification argument.

If your process needs a qualified tool, qualify it yourself under your own
process, on your own machine class, and take ownership of the result.

## Determinism: the exact boundary

**Same artifacts + same machine class ⇒ bit-identical Recordings. The
guarantee stops there. It does not extend across machine classes.**

"Same artifacts" means the identical compiled `sil-run`, the identical
Participant binaries, the identical Manifest bytes, and the identical
dependency versions. A rebuild is a new artifact.

"Same machine class" means the same OS, the same CPU architecture, and the
same libc. Two results from two machine classes may differ in their last
floating-point bit, and nothing in SiL prevents that: the framework does not
own the floating-point behavior of the code inside a Participant, and it does
not police it.

What follows:

- A Recording from another machine class is not a valid bit comparison.
  Compare it with a tolerance, the way a Reference result is compared.
- Pin the container image by digest, not by a mutable tag. The digest is the
  artifact identity a deterministic CI Run needs.
- A developer machine gets best-effort reproduction, not the guarantee.
- The determinism check (`sil check`) proves determinism for one Manifest on
  one machine class at one moment. It does not certify a machine class.
- A Channel with record mode `digest` is covered by its SHA-256: two Runs with
  identical payloads give identical Recordings, and one different payload byte
  is a violation. The Recordings do not hold the payloads, so the check cannot
  show how they differ. A Channel with record mode `off` is not in the
  comparison. `sil check` names both kinds of Channel in its report
  ([docs/channels.md](docs/channels.md#record-modes-and-the-determinism-check)).
- The guarantee assumes Participants that take time only from Virtual time.
  The Clock shim answers the documented clock reads and sleeps of a Process
  participant with `shim=True`, and nothing more. It does not cover Native
  participants. They run in the kernel's own process, and the runner does not
  preload the shim into that process. A Native library must take time only
  from `now_ns`. Put a library that reads the clock in a shimmed Process
  participant ([docs/library.md](docs/library.md#when-the-clock-shim-applies)).

Each Run writes a deterministic JSON provenance side-car next to its Recording:
`<recording>.provenance.json` by default, or the path selected with
`--provenance`. It records the resolved runner, Clock shim, Native libraries,
Process executables, and the files those commands name (an imported FMU archive
among them), their SHA-256 digests, the Manifest hash, the SiL version, and the
machine class. Every Manifest-named path, Process commands included, resolves
against the Manifest's directory. With `--no-recording`, the side-car is
still emitted next to the default `out.mcap` location and its `recording` value
has the state `not_requested`.

The side-car has schema version 2. Each digest has an explicit state:
`calculated`, `omitted`, `unresolved`, `failed` or, for the Recording,
`not_requested`. The runner calculates a `calculated` Recording digest while it
writes. A failed Recording write or close is a Run failure (exit `1`).
`--provenance-mode external` lets a platform own artifact
identity: the runner omits its input and Recording digests, and keeps the
Manifest hash, path and file checks, and Replay verification. SiL does not
verify the identities of the platform. Schema version 1 records keep their
meaning. The [schema and the migration](docs/provenance.md#provenance-side-car)
are in the Run documentation, with a
[runnable platform example](docs/provenance.md#managed-platform-example).

The Manifest hash is the SHA-256 of the exact Manifest file bytes. It identifies
the configuration, not the files that the Manifest names. Replay verification is
on in both modes: it enforces the committed stimulus and is not provenance-only
work. `sil check`, `sil bundle` and comparisons keep their own hashes. The
[qualification](docs/bench/provenance-qualification.md) gives the measured cost
and its limitations.

A failed Run (exit `1` or `2`) also writes a failure report next to its
Recording: `<recording>.failure.json`. It names the failure category, the
Participant, its exit status or signal, the virtual time and index of its last
Step, and the last lines of its stderr
([docs/failure-report.md](docs/failure-report.md#failure-report)). A successful Run writes
none.

## Supported machine classes

SiL supports two machine classes: Linux x86-64 and Linux arm64. Each class is
one CPU architecture on Linux with glibc. On Linux x86-64, `uname -m` reports
`x86_64`. On Linux arm64, it reports `aarch64`. A Recording is bit-identical
within a class. It is not bit-identical across the two classes in general, as
described below.

| Property | Linux x86-64 class | Linux arm64 class |
| --- | --- | --- |
| Operating system | Linux | Linux |
| CPU architecture | x86-64 | arm64, 64-bit |
| libc | glibc, Debian bookworm level or newer | glibc, Debian bookworm level or newer |
| Python | 3.11 or newer, as the distribution metadata declares; the image pins 3.13 | the same |
| Native archive | `sil-native-dev-<VERSION>-linux-x86_64.tar.gz` | `sil-native-dev-<VERSION>-linux-aarch64.tar.gz` |
| Runtime image platform | `linux/amd64` | `linux/arm64` |
| Reference environment | the pinned `runtime` container image in [Dockerfile](Dockerfile), `linux/amd64` | the same pinned image, `linux/arm64` |

The build from source needs OpenSSL 3.0 or newer with its static library, on
either class. A built runner has no OpenSSL runtime dependency
([decision](docs/adr/0006-sha256-backend-static-openssl.md)).

Continuous integration runs the test suite and the determinism gate on both
classes. A test that needs an x86-64 artifact skips on Linux arm64 and names
its reason. These gating Linux jobs use the Python 3.12 of the `ubuntu-24.04`
runner images. On Linux x86-64, continuous integration also runs the test suite
on the declared Python floor, with Debian bookworm's Python 3.11.2, and on the
newest stable CPython. The `test-macos` job uses the Python 3 that `uv venv`
finds on its runner. Other Python versions are declared, not tested. The proof
workflows run on Linux x86-64 only. The release workflow builds
and smoke-tests the native archive of each class on a runner of that class. The
`test-macos` job builds and tests on the macOS development host, described
below.

macOS and Windows are not supported as native hosts. The supported Clock shim
is the `LD_PRELOAD` library on Linux. On Windows, run the Linux
release in WSL2. On macOS, run the runtime image in Docker; on Apple silicon,
the `linux/arm64` image runs natively
([docs/getting-started.md](docs/getting-started.md#windows-and-macos)).

### Development host

macOS arm64 is the maintainers' development host. On each pull request and
each push to `main`, the `test-macos` job of continuous integration builds the
kernel there and runs the C++ tests, the test suite and the determinism gate.
Expect a build from source and the test suite to work on macOS arm64. Tests
that need Linux skip and name their reason.

This is not support. For macOS, there is no release artifact, no
determinism guarantee and no profiling. The build makes the Clock shim as
`libsil_clock_shim.dylib`, and `test-macos` runs its tests, but it is not a
supported Clock-control path. A Recording from macOS is not a valid bit
comparison with a Recording from either Linux class.

### Across machine classes

A Recording from Linux x86-64 and a Recording from Linux arm64 are not
bit-identical in general. The two known causes are:

| Cause | Effect | Action |
| --- | --- | --- |
| Fused multiply-add (FMA). On Linux arm64, GCC computes `a + b * c` with one rounding. On Linux x86-64, it rounds two times. | Some `f64` values differ by one unit in the last place. In the determinism gate, 2 of 10 references differ: `fmu-replay` and `library-window`. | Build the Participant with `-ffp-contract=off`. Then all 10 references are bit-identical on the two classes. |
| Plain `char` signedness. `sil schema import` reads the compiled type: `i8` on x86-64, `u8` on arm64. | An import on each class gives a different Schema, so the Manifest hash differs. A Schema imported on one class is valid on the other. | Import the Schema once, and use that Schema on both classes. |

Python Participants gave equal Recordings on both classes for the inputs of
the qualification runs. This is an observation for those inputs, not a
guarantee: a `libm` function need not round the same way on each class.

### Features that need Linux x86-64

These features stay on Linux x86-64. On Linux arm64 each one refuses or does
not run, with the reason in the table.

| Feature | Reason | On Linux arm64 |
| --- | --- | --- |
| FMI 2.0 Importer | FMI 2.0 has no platform name for Linux arm64 ([binary directories](docs/fmi.md#binary-directories-per-machine-class)). | Refuses with a Manifest error; use FMI 3.0 with `binaries/aarch64-linux/`. |
| Source scopes (`sil/profile_scopes.py`) | The scope code is qualified on x86-64/glibc only (#320). | Refuses with `source scopes need Linux x86-64/glibc`. |
| CPU profile (`sil profile --collector cpu`, perf) | perf is qualified on x86-64 only (#319). A perf check on arm64 (#407) failed its source-line and inlined-frame tests. | Refuses with `the cpu collector needs Linux x86-64`. |
| Function tracing (`proofs/function-tracing`) | The proof uses XRay, which is x86-64 only. | The proof refuses a non-x86-64 host. |
| Source debugging (`proofs/source-debugging`) | The proof packages `x86_64-linux` debug FMUs. | The proof refuses a non-x86-64 host. |
| Proofs with pinned FMUs or tools (ACC FMI, OSMP, openacc) | The pinned third-party FMUs ship only x86-64 binaries. | Not run on arm64; the proofs pin `linux/amd64`. |
| FMI-LS-BUS proof (`proofs/fmi-ls-bus`) | The pinned upstream FMUs are source-code FMUs, and the proof compiles them. But the proof pins its base image to the `linux/amd64` manifest digest and runs with `--platform linux/amd64`, and its evidence and expected values come from Linux x86-64 only. | Not qualified on arm64; the proof pins `linux/amd64`. |

Heaptrack (the heap collector) is not in this list. It runs on Linux arm64
with no change; see the table below.

### Optional profiling backends

`sil profile` uses host tools that SiL does not ship. Ordinary `sil run`,
`sil-run` and the runtime image need neither tool nor any privilege.

| Backend | Qualified | Needs |
| --- | --- | --- |
| Linux perf, CPU collector | perf 6.17.13 (Ubuntu 24.04, the `linux-tools` of the runner kernel, natively) and 6.1.176 (Debian bookworm, in the documented profiling image) on Linux x86-64/glibc, software event `cpu-clock:u`; no hardware counter. Inlined frames with perf 6.17.13 only: with perf 6.1.176 the report gives `inlined_frames_failed` | `kernel.perf_event_paranoid` 2 or less for an unprivileged user, or `CAP_PERFMON` (`docker run --cap-add PERFMON`, [docs/container.md](docs/container.md#profile-in-a-container)) |
| Heaptrack, heap collector | Heaptrack 1.5.0 (Ubuntu 24.04) and 1.4.0 (Debian bookworm), runner scope and unshimmed Process participants, on Linux x86-64/glibc. On Linux arm64/glibc, Heaptrack 1.4.0 passes the heap integration tests; it is not qualified there by #319. | no privilege |

Qualified means the [#319 qualification](proofs/profiling-qualification/README.md)
passed with that version on that host. Other versions, macOS, perf outside the
Run's PID namespace, kernel samples, hardware events and Heaptrack in a
shimmed Process participant are not supported. The CPU collector is x86-64
only; see [Features that need Linux x86-64](#features-that-need-linux-x86-64).

## Covered by the compatibility policy

These are the interfaces a consumer is expected to depend on. A change that
breaks one of them is announced in the release notes of the release that
carries it.

| Interface | Where it is defined | Current version |
| --- | --- | --- |
| Native participant C ABI | [include/sil/participant.h](include/sil/participant.h), plus `arena.h` and `clock_region.h` | `SIL_ABI_VERSION 1` |
| Manifest document | the `sil.manifest` builder and the kernel validator | as validated by the shipped release |
| Step protocol | [docs/step-protocol.md](docs/step-protocol.md) | protocol 2, protocol 1 still accepted |
| Recording contract | MCAP, uncompressed, virtual timestamps only, Manifest hash embedded; a Recording converted by `sil recording csv` embeds the source and mapping digests instead, because no Manifest produced it. Each Channel's record mode: a `full` Channel has no Channel metadata and stores each payload; a `digest` Channel has the Channel metadata `sil_record: digest` and `sil_schema: <Manifest Schema>`, the Schema `sil.Sha256Digest` (one `u8[32]` field `sha256`) and one 32-byte SHA-256 of the payload per Message; an `off` Channel has `sil_record: off`, its Manifest Schema and no Messages. A reader identifies the mode from `sil_record` only ([docs/channels.md](docs/channels.md#record-modes)) | as written by the shipped release |
| Runner command line | `sil-run` (also started as `sil run`), `sil-run --version`, `sil-run --build-info`, and the exit codes `0` ok, `1` run or test failure, `2` Manifest error, `3` determinism violation | as shipped |
| Diagnostics runner | `sil-run-diagnostics`: the `sil-run` command line plus `--diagnostics-out PATH` (default `<recording>.diagnostics.json`), the same exit codes, and `2` when the report path exists or is another artifact of the Run ([decision](docs/adr/0004-opt-in-run-diagnostics-runner.md)) | as shipped |
| Diagnostics command line | `sil run MANIFEST --diagnostics`, `--diagnostics-out PATH` and `--html PATH`: the `sil-run` options, a new report path checked before the Run, and the exit codes of [docs/measuring.md](docs/measuring.md#measure-a-run). The stdout summary text is not covered. | as shipped |
| Diagnostics launcher | `sil-diagnostics-launcher [--status-fd N] [--environment-fd M] RUNNER [ARG...]`: runs the runner as its child, with the environment of descriptor M when given, forwards SIGINT, SIGTERM and SIGHUP, and ends with the runner's exit code or signal; exit `2` usage, `1` fork or wait failure, `127` runner not executable ([contract](docs/diagnostics-report.md#launcher)) | as shipped |
| Profile command line | `sil profile MANIFEST --out DIR --collector cpu` or `heap`, `sil profile render DIR/profile.json` (including offline Activation selections and explicit optional diagnostics), and `sil profile diff BASE/profile.json NEW/profile.json` (including paired optional benchmark inputs), with the options, output rules and exit codes of [docs/profile-report.md](docs/profile-report.md#command). The stdout summary text and the HTML layout are not covered. | as shipped |
| Profile report | the members, statuses, reasons and null reasons of `sil_profile_report` in `DIR/profile.json`, and the normalized files `sil_profile_cpu_samples`, `sil_profile_activation_correlation`, `sil_profile_heap_allocations` ([docs/profile-report.md](docs/profile-report.md)). Measured values, sample counts and the cost of profiling are not covered. | `sil_profile_report` 1 |
| Benchmark command line | `sil benchmark MANIFEST --out DIR` with `--repeats N`, `--warmup N`, `--no-recording`, `--html PATH` and the guard options of `sil run`: serial fresh Runs, a new `--out` checked before the first Run, the per-Run directory layout and the exit codes of [docs/measuring.md](docs/measuring.md#benchmark-repeated-runs). The stdout summary text is not covered. | as shipped |
| HTML report | `sil diagnostics render INPUT.json --html OUTPUT.html` and `--html` of `sil run` and `sil benchmark`: one offline page from a saved report, a new output path, and the exit codes of [docs/measuring.md](docs/measuring.md#html-reports). The page layout and text are not covered. | as shipped |
| Run diagnostics report | the members, units, null reasons and timing scopes of `sil_run_diagnostics` ([docs/diagnostics-report.md](docs/diagnostics-report.md)). Measured values, and the cost of measuring them, are not covered. | `sil_run_diagnostics` 1 |
| Benchmark report | the members, metrics, statistics policy and null reasons of `sil_benchmark_report` in `DIR/summary.json` ([docs/diagnostics-report.md](docs/diagnostics-report.md#benchmark-report-sil_benchmark_report-v1)). Measured values are not covered. | `sil_benchmark_report` 1 |
| Failure report | `<recording>.failure.json` of a failed Run: its fields and `category` values ([docs/failure-report.md](docs/failure-report.md#failure-report)). The `message` and `stderr_tail` text is not covered. | `schema_version` 1 |
| Bounded Recording queries | `sil recording query` and `sil.recording_query` (`RecordingQuery`, `Predicate`, `QueryError`, `render`): field projection, numeric summaries, scalar predicates, source and query identity, evidence locators and completion reports ([contract](docs/recording-queries.md)); exit codes `0` complete, `2` refused, `3` incomplete, `4` limited output after a complete scan. No continuation in v1. Error text and measured resource costs are not covered. | `sil_recording_query` 1, Python API at package version |
| FMI import profiles | [docs/fmi.md](docs/fmi.md): FMI 3.0 co-simulation, and the FMI 2.0 co-simulation profile (scalar `Real`, `Integer` and `Boolean`, OSMP binary variables as bounded byte payloads, `binaries/linux64`). The Importer selects the `binaries/` directory of the host: [per machine class](docs/fmi.md#binary-directories-per-machine-class) | as shipped |
| Native schema-generation tool | installed `silschema` command (`bin/silschema`, shipped together with `bin/_sil_schema_types.py`) and its generated-header contract | as shipped |
| Python API | `sil.manifest`, `sil.participant`, `sil.testing`, `sil.footprint`, `sil.check` with its report (`sil_check_report` 1) and exit codes `0` deterministic, `2` usage error, `3` violation, `sil manifest validate` (`sil.manifest_validate`: `validate`, `Problem`) with its report (`sil_manifest_validation` 1) and exit codes `0` valid, `2` not valid, `sil new participant` (`sil.scaffold`) and exit codes `0` written, `2` refused, `sil.compare` (`read_contract`, `compare`, `render`, `ContractError`, `RecordingError`) with its contract (`sil_comparison` 1), report (`sil_comparison_report` 1) and exit codes `0` pass, `1` fail, `2` usage error, `sil.recording`, `sil recording channels` and `sil recording show` (`sil.recording_view`) with the channels report (`sil_recording_channels` 1), the one-object-per-Message lines of `show --json` (`sil_recording_show` 1) and exit codes `0` ok, `2` usage error or unreadable Recording, `sil.schema`, `sil.fmi` with the `sil fmi inspect` report (`sil_fmi_inspection` 3), proposed mapping (`sil_fmi_mapping` 1) and exit codes `0` compatible, `1` unusable, `2` usage error, `3` mapping rejected, `sil.csv_recording` with its mapping document (`sil_csv_mapping` 1) and receipt (`sil_csv_receipt` 1), `sil fmi replay` (`sil.fmi.authoring`: `author`, `AuthoringError`) with its authoring document (`sil_fmu_replay` 1), receipt (`sil_fmu_replay_receipt` 1) and exit codes `0` written, `2` rejected, `sil fmi couple` (`sil.fmi.coupling`: `couple`, `render_plan`, `AuthoringError`) with its coupling document (`sil_fmu_coupling` 1), receipt (`sil_fmu_coupling_receipt` 1) and exit codes `0` written, `2` rejected, `sil fmi substitute` (`sil.fmi.substitution`: `substitute`, `render`, `AuthoringError`) with its receipt (`sil_fmu_substitution_receipt` 1), the comparison contract it writes (`sil_comparison` 1) and exit codes `0` written, `2` rejected, `sil schema import` (`sil.schema_import`, needs the `sil[dwarf]` extra) with the flat Schema and layout-check header it writes ([docs/library.md](docs/library.md#large-interfaces)) and exit codes `0` written, `2` rejected, and the `sil` console command with its subcommands (`sil --help`) | package version |
| Packaged docs | `sil docs`, `sil docs <topic>` and `sil docs --path`: the command, its options and its exit codes `0` ok, `1` no docs installed, `2` unknown topic. The set of topics, their text and the directory layout are not covered: they describe the installed version and change with it. | package version |
| Packaged examples | `sil examples`, `sil examples --path` and `sil examples --dir DIR`: the command, options, exported directory layout and exit codes `0` ok, `1` no examples installed, `2` invalid arguments or refused copy. Example contents are editable starting points, not public Python APIs. | package version |
| Agent skill | `sil skill install` with `--dir` and `--user`, the paths it writes (`.agents/skills/sil/SKILL.md`, the `.claude/skills/sil` link) and its exit codes `0` written, `1` no skill installed or not writable, `2` usage error or refused. The text of the skill is not covered: it is generated for the installed version and changes with it. | package version |
| Container entry point | `sil-run` as `ENTRYPOINT`, `/workspace` as the mount point, non-root UID 10001 | image version and digest |

SiL is below 1.0. A breaking change is possible in any release, but it is named
in that release's notes and never made silently.

When relocating the installed schema generator, keep `silschema` and
`_sil_schema_types.py` together. The companion file is required distribution
content; its Python names are private implementation details, not a supported
import API. The command still requires only Python's standard library.

The generated-header contract: `silschema` writes one packed C struct for each
Schema, named `c_ident(name)` (each `.` in the Schema name becomes `_`), and a
packed-size check for C11 (`_Static_assert`) and for C++17 (`static_assert`).
The header compiles as C11 and as C++17. Before `silschema` writes output, it
applies this naming rule:

| Name | Rule |
| --- | --- |
| Field name | matches `[A-Za-z_][A-Za-z0-9_]*`; is not a C11 or C++17 keyword; does not contain `__`; does not start with `_` followed by an uppercase letter; does not end in `_t`; is not a `<stdint.h>` macro name, such as `INT8_MAX`, `UINT64_C` or `SIZE_MAX`; is unique in its Schema |
| Field type | one of `u8`, `u16`, `u32`, `u64`, `i8`, `i16`, `i32`, `i64`, `f32`, `f64`; an optional `count` is an integer `>= 1` |
| Schema | has one or more fields |
| Schema name | one or more `.`-separated segments, each segment obeys the field-name rule; does not start with `_`; the mapped C name obeys the field-name rule |
| Mapped Schema name | `c_ident(name)` is unique in the Schema set |

If a Schema breaks the rule, `silschema` names the Schema, the field and the
rule, writes no output file, and exits `2`. It does not rename a name. The
Manifest builder and the kernel do not apply this rule, so a Schema that only
Python or Process participants use can have any name. `sil schema import` applies the same rule
to the Schemas it writes.

## Explicitly implementation details

Do not build on these. They change without notice and without a release note.

- Kernel internals: scheduler ordering structures, the interceptor plan,
  router internals, and every C++ header under `kernel/`.
- `sil-run-instrumented`, its copy-counter report, and every other
  development build target. They are not part of a production installation.
  `sil-run-diagnostics` is the one installed measurement runner.
- Anything under `tests/`, `tools/bench_*`, `tools/diagnostics_overhead.py`, and the schemas
  that serve them. They are fixtures for this repository's own checks.
- The `acceptance` container image target and everything it adds under
  `/opt/sil/reference`.
- Everything under `proofs/`, the images those proofs derive, and the paths
  those images create. They are adoption evidence produced against a release
  or a checkout, not an interface this project keeps stable.
- The container filesystem layout beyond the entry point and `/workspace`:
  installation paths, the Python virtual environment location, and layer
  structure.
- Any Python name with a leading underscore, and any module not listed in the
  table above.
- Diagnostic message text. Depend on exit codes, not on strings.
- Manifest hash values across releases. The hash identifies one Manifest for
  one release; a release may change canonicalization, and it says so when it
  does.

## What support means

SiL is maintained by one person, in the open, with no service level. Fixes go
into the latest release only; see [SECURITY.md](SECURITY.md) for the version
policy and for vulnerability reports. Questions and defects belong in
[GitHub issues](https://github.com/Stevie1704/sil/issues). There is no private
support channel and no paid support.
