# Agent guide

This guide is the entry point for a coding agent that helps a user test a
system under test (SUT) with SiL. Read it with `sil docs agent-guide`. These
docs are for the installed version: `sil docs` lists the topics, and
`sil docs --path` prints their directory, so you can search them with `grep`.

To let a coding agent find SiL without this guide, run `sil skill install` in
the project. It writes the agent skill of the installed version to
`.agents/skills/sil/SKILL.md` and links `.claude/skills/sil` to it. The agent
then loads the skill for SUT, FMU, Manifest, Recording and Run tasks.
`--user` installs it into the home directory, and `--dir DIR` into `DIR`.
Run the command again after you upgrade SiL: the skill names its version.

For the guides' adapter, binding and regression preparation files, run
`sil examples --dir examples` in a new working directory. Then run their
`examples/...` commands there. `sil docs examples` describes the exported
sources and the native installation or compiler each workflow needs.

## What SiL is

SiL runs virtual ECUs (vECUs) and models deterministically in Virtual time.
One Run executes one Manifest and writes one Recording. The same artifacts on
the same machine class give bit-identical Recordings. The terms in this guide
(Run, Manifest, Participant, Channel, Schema, Recording) have exact meanings:
read `sil docs glossary`.

| Part | What it is |
| --- | --- |
| Manifest | A canonical JSON file, SHA-256 hashed, the single input of a Run. Write it with the `sil.manifest` Python builder. |
| Participant | The code that a Run schedules: a Native participant (a shared library against the C ABI), a Process participant (an executable that speaks the Step protocol), or a Replay participant. |
| Channel | A typed connection between Participants. Its Schema gives the payload layout. |
| Recording | An MCAP file with virtual timestamps only. |

## Onboard a SUT

Do the steps in this order. Each step names the topic to read.

1. **Inspect the SUT.** Find out how it can join a Run:
   - An FMU: run `sil fmi inspect model.fmu --json`. Read `sil docs fmi`.
   - A C library: read `sil docs library`. For a large C interface, `sil schema
     import` writes a Schema from the DWARF data of the object file (it needs
     the `sil[dwarf]` extra).
   - An executable: it must speak the Step protocol. Read
     `sil docs step-protocol`. A Python Participant uses `sil.participant`.
   - A C application against the Native ABI: read `sil docs adas-reference`.

   To start a new Participant, run `sil new participant --process NAME` or
   `sil new participant --native NAME`. It writes a minimal Participant and a
   `manifest.py` script. This script writes a Manifest that runs the
   Participant. The result runs and passes `sil check` with no edits. Read `sil docs running`.
2. **Author the Manifest.** Use the `sil.manifest` builder (`Manifest`,
   `add_schemas`, `add_channel`, `add_process`, `write`). `sil docs
   getting-started` names the packaged ACC example
   (`python -m sil.examples.acc.manifest acc.json`), a complete Manifest to
   copy from. For FMUs, `sil fmi couple`, `sil fmi replay` and
   `sil fmi substitute` write the Manifest for you: read `sil docs
   fmu-coupling` and `sil docs recorded-input`. `sil-run` finds a bare
   Process participant command, such as `python3`, on its own `PATH`. So
   activate the environment that has `sil` installed before the Run, or the
   Run fails with `No module named 'sil'`. To select between a bare name and
   an absolute path, read the Process participant command section of `sil
   docs process-participants`. For a Channel with large payloads, such as camera frames,
   set its record mode: read "Choose what the Recording stores" below.
3. **Validate.** `sil manifest validate manifest.json --json` checks the
   Manifest without a Run. `sil-run` stops at the first error, but this
   command lists every error with its JSON path and a fix hint. Fix all
   errors, then run. Exit
   code `0` is valid, `2` is not. Read `sil docs running`.
4. **Run.** `sil run manifest.json -o out.mcap` starts the native `sil-run`,
   and `sil check` uses it too. The wheel does not contain `sil-run`: it must
   be on `PATH` from a native installation, or you run in the container image
   (read `sil docs container`). Read `sil docs running` for the exit codes,
   `sil docs failure-report` for the guards and `sil docs
   process-participants` for the Clock shim.
5. **Check.** `sil recording channels out.mcap` lists the Channels of the
   Recording, and `sil recording show out.mcap --channel NAME --from T --to T`
   prints what a Channel carried in a virtual-time interval, decoded with its
   Schema: read `sil docs running`. `sil recording query` projects fields,
   summarizes numeric values, or locates a comparison or threshold crossing
   with bounded output and an explicit completion report: read
   `sil docs recording-queries`. `sil check manifest.json` runs the
   Manifest twice and fails on any Recording difference. It reports the first
   difference, and `--keep DIR` keeps both Recordings. `sil compare`
   compares a Recording with a reference under a contract: read `sil docs
   comparison`. To keep a case for CI, seal it as a regression bundle: read
   `sil docs regression-bundles`.

## Choose what the Recording stores

Each Channel has a record mode: `full` (the default), `digest` or `off`. It
sets what the Recording stores for each Message of that Channel. Participants
see the same Messages in each mode. Do these steps for each Channel of a
Manifest you author:

1. **Select the mode.** Use the first row that applies:

   | The Channel carries | Mode | What you keep |
   | --- | --- | --- |
   | data that you replay, read field by field, or compare with `sil compare` under a tolerance | `full` | each payload |
   | large sensor data (camera frames, point clouds, radar cubes) that only must be the same in two Runs | `digest` | the SHA-256 of each payload, with its time and order |
   | preview or debug output that is not evidence | `off` | nothing; the Channel stays declared |

   Keep control, state, object-list and ground-truth Channels `full`: they are
   the evidence of the Run. A dataset of the pixels is a separate product: a
   Participant or the simulator adapter writes it, not the Recording.
2. **Declare it** with `record=` in the builder. Leave `full` Channels without
   it, so their Manifest bytes do not change:

   ```python
   m.add_channel("camera.frames", schema="sensor.Frame", transport="shm",
                 record="digest")
   m.add_channel("debug.overlay", schema="sensor.Frame", record="off")
   m.add_channel("ego.state", schema="veh.State")
   ```

   In Manifest JSON, it is the Channel key `"record": "digest"`.
3. **Validate.** `sil manifest validate manifest.json --json`. An unknown mode
   is a Problem (exit `2`). A Replay participant that replays a `digest` or
   `off` Channel of its Recording is also a Problem: only a `full` Channel has
   payloads to replay.
4. **Run, then confirm the modes.** `sil recording channels out.mcap --json`
   gives each Channel's `record`. A `digest` Channel has the `schema`
   `sil.Sha256Digest` and one field, `sha256`; `source_schema` is its Manifest
   Schema. `sil check manifest.json --json` lists the `digest` and `off`
   Channels in `record_modes`. It proves that the payloads of a `digest`
   Channel are identical, and it proves nothing about an `off` Channel.

The step is done when every Channel has the mode of the first row that applies,
`sil manifest validate` exits `0`, and `sil recording channels` shows the modes
you declared.

If `sil check` reports a violation on a `digest` Channel, the Recordings do not
hold the payloads that differ. Set that Channel to `full` and run `sil check
--keep DIR` again to read them. The full contract, the MCAP layout and what
each tool does with each mode, with exit codes: `sil docs channels`, section
"Record modes".

## Investigate a failed Run

Use these steps when a Run, a regression bundle or a matrix case fails. They
use only the commands of this guide.

1. **Classify the failure first.** A matrix status is not a diagnosis:
   `behavioral-failure` also includes a Participant that missed its response
   deadline. Read the `exit_code` of each Run in the bundle `summary.json`. A
   Run that exited `1` and wrote `<recording>.failure.json` did not complete.
   Its `category`, `participant` and `virtual_time_ns` tell what stopped it.
   Such a Run has no comparison, so it has no behavioral verdict. A Run that
   exited `0` and failed a comparison is a behavioral failure.
2. **Find where it starts.** Read `<comparison>.comparison.json`. Its
   `first_divergence` gives the Channel, the field, the observation time and
   the publication time. It is a lead, not the cause. Read the other fields
   and the inputs near that time with `sil recording show --channel NAME
   --from T --to T --json`. Its `t_ns` is the publication time. A Sample time
   is a payload field: do not mix the two.
   For long Recordings, use `sil recording query --channel NAME --field FIELD
   --where FIELD cross-up LIMIT --max-results 1` to locate a threshold crossing,
   then project nearby inputs in a half-open publication-time window. Check
   `scan.complete` and `scan.matches`, since empty returned results can also
   mean truncated output or an incomplete scan. Summaries are not a substitute
   for exact predicate scans. The versioned query report supplies the source
   digest and Message index needed to cite equal-time evidence; read
   `sil docs recording-queries` for its window and crossing context rules.
3. **Know what the evidence covers.** A failed Run can leave a partial
   Recording: `sil recording channels` gives the last time of each Channel.
   Make no statement about a time after it. When a Recording, a report or a
   bundle is missing, say so. Do not fill the gap.
4. **Test a hypothesis with a new Run.** For each hypothesis, write down what
   it predicts for a Run that you can do. Select a Run for which the
   hypotheses predict different results. Copy the bundle into a new
   directory. Change only its Manifest. Seal the new bundle. Run it with
   `sil bundle run` into a new evidence directory. Do not change the original
   bundle, its evidence, its comparison contract or its references. A
   tolerance that you relax until the case passes is not a diagnosis.
5. **Keep the regression case.** Keep the sealed follow-up bundle that shows
   the failure, with the original contract and references. Add it to the
   matrix with its lock digest.
6. **Report.** Keep observations (artifact digest, Channel, field, `t_ns`,
   value), hypotheses, experiments, conclusions and open alternatives apart.
   Two events at the same time do not show a cause. When the evidence does
   not decide, the result is "inconclusive", with the evidence that is
   missing.

[proofs/agent-investigation](../proofs/agent-investigation/README.md) shows
these steps on four cases, with a real agent trial and checks of its claims.

## Interpret saved measurements

Use this workflow when the user supplies diagnostics, benchmark results or a
profile and asks what they mean, where the cost lies or whether a change
helped. Start with the saved evidence; collecting a new Run is a follow-up
experiment when the question needs it.

1. **Identify the evidence.** Read the JSON report's type and version:
   `sil_run_diagnostics` or `sil_benchmark_report` uses `sil docs
   diagnostics-report`; `sil_profile_report` uses `sil docs profile-report`.
   Read "Measure a Run" or "Profile a Run" below for the metric meanings
   and limits, starting at the report-reading step. If only terminal output
   or HTML is available, explain the visible findings and identify the JSON
   and referenced normalized files needed to verify or explore them.
2. **Establish coverage.** Check the recorded Run outcome and measurement
   completeness separately, including capture and correlation status for
   profiles. Read unavailable reasons, collection loss, symbolization quality
   and retained-data bounds where relevant. State which part of the question
   the available evidence can answer; missing evidence stays unknown.
3. **Explain the dominant measured costs.** Choose the metric that answers
   the question: phases for Run wall time, Task/Step timing for slow
   Activations, CPU self/inclusive hotspots for sampled work, or allocation
   metrics for heap activity. Cite each finding's artifact and JSON member,
   value, unit, measurement scope and denominator where applicable. Apply
   the limits in the sections below before attributing a cost to a
   Participant, function or allocation site. Distinguish an observed hotspot
   from a hypothesis about why it is expensive.
4. **Check comparisons before claiming improvement.** Inspect host/build
   identities, Manifest, measurement configuration, scope and completeness
   on both sides, and explain relevant differences. Read absolute values
   alongside shares and their denominators: a smaller CPU share alone does
   not establish a speedup. Use the repeated-Run context described below to
   assess timing changes; one pair of profiles supplies no significance
   verdict.
5. **Choose the next discriminating measurement.** If an explanation remains
   uncertain, state the competing hypotheses and propose a measurement for
   which they predict different outcomes. For example, a slow Process Step
   with little sampled CPU work leaves waiting and incomplete CPU sampling
   as alternatives; inspect capture coverage before proposing another
   capture. To test an optimization's effect on Run time, benchmark both
   configurations under comparable conditions.
6. **Report the answer.** Lead with the supported finding, give its evidence
   and material limits, and separate hypotheses from conclusions. Finish
   with the proposed experiment when needed, or state that the supplied
   evidence answers the question.

## Measure a Run

Use these steps when the user asks how fast a Run is, which Participant is
slow, or how much CPU time or memory a Participant uses. Read
`sil docs measuring` and the contract in `sil docs diagnostics-report`.

1. **Select the command.** For one Run, use `sil run MANIFEST -o run.mcap
   --diagnostics`. It writes `run.mcap.diagnostics.json`. To compare values or
   to see their spread, use `sil benchmark MANIFEST --out DIR`. It writes
   `DIR/summary.json`. The default is 1 warm-up Run and 5 measured Runs. Do
   not compare a value of one Run with a value of another configuration:
   use `sil benchmark` for both.
2. **Read the JSON, not the stdout summary or the HTML report.** The summary
   text can change in any release, and the HTML report is for people. Check
   the exit code first. A Run report with `completeness.run_complete` false,
   or a benchmark with `status.complete` false, has partial values.
3. **Find the values for the question.**

   | Question | Run report member | Benchmark member |
   | --- | --- | --- |
   | How long does the Run take? | `observational.run_wall_time.wall_ns`, `observational.phases` | the `run_wall_ns` and phase metrics in `aggregates.metrics` |
   | Is the Run faster than real time? | `observational.virtual_time_speed.scheduled_factor` | the `scheduled_factor` metric |
   | Which Task or Step is slow? | `observational.tasks`: `timing.p50_ns`, `p95_ns`, `max_ns` and `slowest` of each row | the Run reports in `runs[].report` |
   | How much CPU time or memory does a Participant use? | `observational.resources.process_participants`, and `runner` for Native participants | the `process_*` metrics, with `participant`, and the `runner_*` metrics |

4. **Treat an unavailable value as unknown.** A null value has its reason in
   the `unavailable` map next to it. Do not use zero or an estimate instead.
5. **Do not make these conclusions.**
   - The values come from the instrumented `sil-run-diagnostics`. They are
     not timings of `sil-run`.
   - A Process Step time includes IPC and waiting for the operating system.
     It is not the time of the algorithm alone.
   - Do not add the peak memory of different processes. Native participants
     have no record of their own: their cost is in the `runner` record.
   - Do not add or average percentiles of different Runs. A maximum is not a
     worst-case execution time.
   - A timing value does not show if a Run is deterministic. Use `sil check`.
6. **Report** each value with its unit, its scope, the host from the report
   `host` member, and the number of measured Runs.

## Profile a Run

Use these steps when the user asks which function or allocation site inside
a Participant is expensive, after "Measure a Run" named the Task or Step.
Read `sil docs profiling` and the contract in `sil docs profile-report`.

1. **Check the host.** Linux glibc with perf (CPU, x86-64 only) or Heaptrack
   (heap, x86-64 or arm64) installed. If `sil profile` stops in preflight (exit `1`), report
   the missing tool or permission that stderr names. The host owner decides
   a host change; `sil profile` makes none.
2. **Select one collector and one scope.**
   - CPU: `sil profile MANIFEST --out DIR --collector cpu --activations`.
     Add `--modules-from ARCHIVE` for each FMU archive, or its functions
     have no names.
   - Heap: `--collector heap --runner` for Native participants (all in one
     scope), or `--participant NAME` for one unshimmed Process participant
     or FMU group.
3. **Read `DIR/profile.json`.** Check the exit code, then `run.status` and
   `capture.status` separately: a Run failure keeps its own exit code. A
   capture that is not `complete` has partial evidence; its `reasons` say
   why.
4. **Find the values for the question.**

   | Question | Member |
   | --- | --- |
   | Which function uses CPU? | `capture.hotspots.self` and `inclusive` (sample weights, an estimate) |
   | Which Task or Step ran the samples? | `activation_correlation.summary.tasks` and `samples` (classes) |
   | Which site allocates or churns? | `capture.analysis.hotspots.self`: `allocations`, `allocated_bytes`, `temporary_allocations` |
   | Are names and lines trustworthy? | `capture.modules[].debug.status`, `capture.symbolization` |

5. **State these limits with the result.** A sample weight is not a function
   duration. `window_associated` is not proven Step work. Outstanding bytes
   at capture end are not a leak. There is no allocation history per Step
   and no total per Native participant or FMU instance. A profile describes
   this host build.
6. **Explore offline.** Run `sil profile render DIR/profile.json --html
   profile.html`. The CPU flame graph uses sampled-weight widths, supports
   zoom/search, and shares the explorer filters. With `--activations`, select
   an interval in the timeline to inspect its samples; links from the Task
   table and timeline open a Task drill-down. Keep `execution_context` and
   `window_associated` separate. Read the denominators, zero-sample
   Activations, incomplete observation regions and bounded remainders. The
   exact gap boundaries are not retained; blank space is not idle CPU time.
7. **Compare captures.** Use `sil profile diff BASE/profile.json
   NEW/profile.json --html diff.html`, with both portable sets. Check the
   identities and warnings first. CPU compares shares with both denominators;
   per-Task shares require complete correlation on both sides. Heap compares
   allocation metrics per site. One Run each supplies no significance
   verdict, and small share changes may be sampling noise. Exit `0` means
   rendered, `1` output write failed, `2` invalid/missing or mismatched input
   or an output collision. Read `sil docs profile-report` for bounds.
8. **Hand over** `profile.json` with the normalized files that it names, or
   the HTML of `sil profile render`. Share `cpu/perf.data` only as a core
   dump: it holds copies of stacks.

To follow a retained outlier, use `sil profile render DIR/profile.json
--participant NAME --task NAME --activation-index N --html selected.html`.
These are offline selections: they never change what was collected. Task
requires Participant; an exact nonnegative index requires both and excludes
`--from`/`--to`. Time bounds are integer Virtual-time nanoseconds in
`[from,to)`. Paged navigation reaches retained Activations beyond the initial
display; captures above interactive budgets require a narrower offline
selection. An absent correlation interval stays missing.

Explicitly add `--diagnostics DIR/run.diagnostics.json` to inspect its
digest-matched full measurement scope and reservoir-qualified quantiles.
Without it, duration rankings describe retained completed intervals only.
Use the selected Activation's editable `sil recording query` recipe to
choose Channel, fields and publication-time bounds. Compare the expected
Recording SHA-256 with the query report's `source.sha256` and check scan and
output completeness. A missing/moved Recording or absent digest leaves the
handoff unavailable/unverified. Equal Virtual time identifies no Message or
cause; payload Sample time remains separate.

The offline caller view follows retained stacks toward callers of a selected
function/site. Recursive occurrences contribute once per sample/allocation
row; sampled relationships are not call counts. CPU source-line hotspots
partition captured leaf samples by module/file/line plus an unknown bucket;
they neither read source files nor establish code coverage. Keep elapsed host
duration, estimated sampled weight and sample count distinct.

For repeated measurement context, supply both `--base-benchmark PATH` and
`--new-benchmark PATH` to `sil profile diff`. They are separate experiments
from the profiles. Read their digests, hosts, policies, identities, warm-ups,
measured-run counts and mismatches. Absolute estimated sampled weights can
change while shares stay equal. Never pool per-Run percentiles or infer
significance from one pair of profiles. New collector investigations remain
[explicitly deferred](profiling-investigation-decisions.md).

## Machine-readable output

Use exit codes, not message text. Message text can change in any release.

| Command | Output |
| --- | --- |
| `sil fmi inspect --json` | the `sil_fmi_inspection` report |
| `sil manifest validate --json` | the `sil_manifest_validation` report |
| `sil check --json` | the `sil_check_report` report |
| `sil compare --json` | the `sil_comparison_report` report |
| `sil recording channels --json` | the `sil_recording_channels` report |
| `sil recording show --json` | one `sil_recording_show` JSON object per line and per Message |
| `sil recording query` | a bounded `sil_recording_query` version 1 report, including scan/output completion and source/evidence identity |
| `sil recording csv --receipt`, `sil recording window --receipt` | a JSON receipt |
| `sil fmi couple --receipt`, `sil fmi replay --receipt`, `sil fmi substitute --receipt` | a JSON receipt |
| `sil run` | the Recording and its `<recording>.provenance.json` side-car |
| `sil run`, on a failed Run | the `<recording>.failure.json` report: which Participant failed, how, at which Step and virtual time, and its stderr tail (`sil docs failure-report`) |
| `sil run --diagnostics` | the `sil_run_diagnostics` report, `<recording>.diagnostics.json` by default, and a summary on stdout (`sil docs measuring`, `sil docs diagnostics-report`) |
| `sil benchmark --out DIR` | `DIR/summary.json`, a `sil_benchmark_report` with every Run report embedded, a directory of evidence per Run, and a summary on stdout (`sil docs measuring`, `sil docs diagnostics-report`) |
| `sil profile --out DIR` | `DIR/profile.json`, a `sil_profile_report`, with the raw capture and the normalized files it names, and a summary on stdout (`sil docs profile-report`) |
| `sil profile diff BASE/profile.json NEW/profile.json` | A terminal comparison, optionally standalone HTML with `--html`; shares, denominators, identities and warnings (`sil docs profile-report`). Message text is not a machine-readable contract. |
| every command | the exit code: `sil docs running` lists those of a Run |

`sil docs support` says which interfaces and report versions are stable, and
which are implementation details.
