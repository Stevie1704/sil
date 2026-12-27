# Scheduler verification

[Documentation index](README.md) · [Architecture](architecture.md)

Generated trace regressions check how the kernel orders Native Tasks, Process
Steps and replayed Messages ([#404](https://github.com/Stevie1704/sil/issues/404),
[#474](https://github.com/Stevie1704/sil/issues/474)). They run real Manifests
through `sil-run` and compare the complete stored Publish order with an
independent oracle. They run in `make test` and in the ordinary PR job.

## The scheduling contract

The contract covers successful Runs. A periodic entry is one Native Task or
Process Step. It has a positive period, an offset (zero for a Process Step)
and a signed priority. A Replay participant supplies a Recording with
nondecreasing timestamps and may declare a priority. The Run Duration and
all times are `uint64_t` values.

- A periodic entry is due exactly once at every time `offset + k × period`,
  for an integer `k ≥ 0`, with a result in `[0, duration_ns)`. The contract
  uses mathematical integers. A next time that `uint64_t` cannot represent
  never wraps into an earlier Slot or affects another entry.
- Each replayed Message in the same half-open interval is due at its recorded
  time, even between periodic Activations. Messages at the same time from one
  Recording stay together in stored order.
- Slots run in increasing Virtual time. Within a Slot, Replay without priority
  publishes first, even before the minimum signed priority. Replay with an
  explicit priority, including zero, takes its place among periodic Activations
  in increasing priority order.
- Registration order breaks ties. Each periodic entry and each Replay
  participant gets a distinct index in name-sorted Participant setup order,
  whatever the authoring order. Tasks within one Native participant register
  in declared order.

## Generated trace regressions

`tests/test_scheduler_trace.py` runs each case through `sil-run`.
`tests/scheduler_trace.py` holds the cases, the oracle and the trace reader.

- Each Participant publishes on its own Channel. Each periodic Activation
  publishes one marker with its Virtual time and Task index. Native participants
  use the `trace_tasks` fixture. Process participants use
  `tests/participants/trace_step.py`.
- Each Replay participant gets a small local Recording. Its markers carry
  the input timestamp and zero-based Message index, so even Messages in a
  burst are distinguishable.
- The Manifest lists the Participants in authoring order. `Manifest.write`
  sorts the keys, so the test writes the file itself. A case that authors the
  Participants out of name order then tests the name-sorted setup.
- The oracle enumerates periodic times over Python integers and takes Replay
  timestamps from the case inputs. A stable sort by time, priority and
  registration index preserves the order of each burst. The reader keeps
  stored Publish order without sorting or deduplication.
- The corpus combines fixed cases with 48 generated periodic cases and 12
  generated mixed cases. Each mixed case includes Native, Process and both
  Replay priority modes. It has a Replay-only Slot at 1 ns, bursts coincident
  with a Step, and input at the exclusive Duration boundary. Each case has
  its own seed derived from `CORPUS_SEED`. The suite limits each expected
  trace to 400 markers and each Run to 60 seconds.

A failure names the case, the first differing entry (or an early or extra end
of the trace), the input schedule, and the command that runs the case again:

```sh
.venv/bin/python -m pytest tests/test_scheduler_trace.py -k 'mixed-replay-004'
```

## Evidence boundary

- The regressions show that `sil-run` agrees with the contract on the cases
  that they execute. They do not prove that the C++ scheduler is correct for
  other inputs.
- Each of these changes to `kernel/src/engine.cpp` fails cases: a reversed
  registration-index tie-break, and an Activation allowed at the duration.
- The interceptor drops every Publish at or after Duration. Both periodic
  fixtures fail the Run on such an Activation. For Replay the trace checks
  only which Messages reach the Recording. It cannot reveal work that leaves
  no stored marker.
- `tests/test_replay_bounded.py` separately covers regressing timestamps.
  Routing and delivery, failure paths and Participant behavior remain outside
  this contract.
