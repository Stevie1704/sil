# Documentation

Start with the [repository overview and quick start](../README.md).
Commands in the guides run from the repository root unless stated otherwise.
The [documentation site](https://stevie1704.github.io/sil/) publishes these
guides from `main` with search; it is development documentation.

## User guides

An installed SiL contains the user guides of its version: `sil docs` lists
them, and the [agent guide](agent-guide.md) is the entry point for a coding
agent.

| Task | Guide |
| --- | --- |
| Understand the execution model | [How SiL works](how-sil-works.md) |
| Select how a system under test joins a Run | [Choose an integration](integrations.md) |
| Get from an installed SiL to a passing `sil check` for a Native library, a C/C++ vECU or an FMU | [First Run](first-run.md) |
| Onboard a system under test as a coding agent | [Agent guide](agent-guide.md) |
| Get adapters, bindings and preparation scripts without a checkout | [Installed examples](examples.md) |
| Run the ACC example or install a staged release | [Examples and installation](getting-started.md) |
| Know the Run contract and its exit codes, validate a Manifest, start a Participant, or read a Recording | [Running simulations](running.md) |
| Record provenance and verify Run inputs | [Provenance side-car](provenance.md) |
| Read the report of a failed Run | [Failure report](failure-report.md) |
| Find a Process participant command, stop its descendants, or run an opaque vECU with the Clock shim | [Process participants](process-participants.md) |
| Use shared-memory Channel Transport, record modes, or bounded subscriber routes | [Channels](channels.md) |
| Measure a Run, benchmark repeated Runs, and read their HTML reports | [Measuring Runs](measuring.md), [what the measurements mean](measuring.md#what-the-measurements-mean), [report contracts](diagnostics-report.md) |
| Profile CPU time or allocations of a Run | [Profile a Run](profiling.md), [profile report contract](profile-report.md) |
| Import and inspect an FMU, bind variables, or connect network terminals | [FMI importer](fmi.md) |
| Convert CSV data and replay it into an FMU | [Recorded input and FMU replay](recorded-input.md) |
| Couple FMUs through Channels or replace one with replay | [Coupling and substituting FMUs](fmu-coupling.md) |
| Design a camera-based closed loop with an external simulator | [Visual integration guide (HTML)](closed-loop-camera.html) — proposed adapter, timing and implementation path |
| Bring an existing C library into a Run | [Shared-library participants](library.md) |
| Run a C application through the Native ABI and compare it | [Native ADAS reference application](adas-reference.md) |
| Select a replay window, warm up a target, or replay long Recordings | [Replay](replay.md) |
| Find exact matches or summarize selected Recording fields with bounded output | [Bounded Recording queries](recording-queries.md) |
| Open a Recording in an external viewer such as Foxglove, or play it to Foxglove's playback controls | [Visualization export and served playback](visualization.md) |
| Compare outputs against a reference trajectory | [Comparisons](comparison.md) |
| Seal and run regression cases and matrices | [Regression bundles](regression-bundles.md) |
| Run a sealed regression matrix in GitHub Actions with the pinned image | [Regression bundles in CI](ci.md) |
| Run one Manifest in a Linux container | [Container deployment](container.md) |
| Start a Run as a Kubernetes Job that a platform service starts, with inputs from blob storage | [Kubernetes Jobs](kubernetes.md) |
| Find acceptance evidence and maintained models | [Acceptance proofs](acceptance.md) |
| Understand routing measurements and memory costs | [Performance](performance.md), [routing baseline](bench/routing-baseline.md), [large-message baseline](bench/large-message-routing-baseline.md), [diagnostics overhead](bench/diagnostics-overhead.md), [record mode digest](bench/record-mode-digest.md), [provenance qualification](bench/provenance-qualification.md), [ADAS execution cost](../proofs/adas-cost/README.md) |

## Architecture and contracts

- [Architecture and repository map](architecture.md) describes the current
  module responsibilities and build ownership.
- [GLOSSARY.md](../GLOSSARY.md) defines the domain vocabulary used throughout the
  code and documentation.
- [Scheduler verification](scheduler-verification.md) states the scheduling
  contract, the generated trace regressions that check `sil-run` against it,
  and the boundary of that evidence.
- [Step protocol](step-protocol.md) is the normative Process participant
  protocol. [Public headers](../include/sil/) define the native and shared-memory
  interfaces. [SUPPORT.md](../SUPPORT.md) defines compatibility and support.
- [DESIGN.md](../DESIGN.md) records the original architecture and its historical
  amendments. Its original milestone and deferred-work statements must be read
  together with the later decisions.
- [docs/adr/](adr/) contains accepted architectural decisions, including
  [FMU groups](adr/0001-connected-fmus-in-one-process-participant.md),
  [terminal replay timing](adr/0002-a-replayed-terminal-lands-on-its-own-instant.md),
  [maintained CAN models](adr/0003-maintained-can-model-at-the-edge.md)
  and the [opt-in diagnostics runner](adr/0004-opt-in-run-diagnostics-runner.md),
  whose [report contracts](diagnostics-report.md) are versioned. The
  [profile report contract](profile-report.md) is the versioned evidence of
  `sil profile` (#313; Linux x86-64 with perf).
  Record new architectural decisions here; consult the applicable ADR and its
  status when an older design statement differs. The
  [live observation and Run control](adr/0005-live-observation-and-run-control.md)
  ADR is accepted: it defers live mode and records its contract. The
  [SHA-256 backend](adr/0006-sha256-backend-static-openssl.md) ADR links
  OpenSSL EVP statically for kernel hashing (#325). The
  [source-owned Native scopes](adr/0007-source-owned-native-scope-observer.md)
  ADR accepts the [source-scope contract](proposals/native-source-scopes.md)
  (#360), and it is implemented (#371, #372, #373).
- [docs/decisions/](decisions/) retains the historical
  [consumer capability gate](decisions/118-consumer-capability-gate.md) and
  the scoped [Native ADAS reference decision](decisions/222-native-adas-reference.md),
  the [reference execution-cost baseline](decisions/229-reference-execution-cost.md)
  and the [external C and FMU target selection](decisions/230-external-adas-targets.md).
  It is the evidence required for expanding kernel scope, rather than another
  location for new ADRs.
- [Proposals](proposals/) and [research](research/) describe prospective work
  and investigation; they do not establish implemented or supported behavior.
  The [live visualization qualification](research/live-visualization-qualification.md)
  is the evidence for the accepted ADR 0005 (live mode deferred).

## Contributing and releasing

See [CONTRIBUTING.md](../CONTRIBUTING.md) for contribution terms and required
checks, [releasing](releasing.md) for the release process, and
[release notes](releases/) for published changes. Agent-specific repository
instructions live in [AGENTS.md](../AGENTS.md) and [docs/agents/](agents/).
