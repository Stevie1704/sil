# Failure report

[Documentation index](README.md) · [Running simulations](running.md)

When `sil-run` has accepted its command line, a Run that ends with exit `1` or
`2` writes a failure report next to its Recording: `<recording>.failure.json`.
A usage error writes no report, and an output on a Replay input
([Run contract](running.md#run-contract)) writes no report. With `--no-recording`, the
report goes next to the default `out.mcap` location, like the provenance
side-car. A
successful Run writes no report, and it removes a report that an earlier
failed Run left at the same path. The report adds facts to the diagnostic
line. It does not change the exit code.

```json
{"category":"exit","exit_code":1,"exit_status":3,
 "message":"participant 'controller' exited unexpectedly with status 3 during Step 3 at virtual time 30000000 ns",
 "participant":"controller","schema_version":1,"signal":null,
 "stderr_tail":["Traceback (most recent call last):","..."],
 "step_index":3,"virtual_time_ns":30000000}
```

| Field | Value |
| --- | --- |
| `schema_version` | `1` |
| `exit_code` | the exit code of the Run |
| `category` | what went wrong, from the table below |
| `message` | the first diagnostic line, without the `sil-run: ` prefix |
| `participant` | the name of the Participant that failed, or `null` |
| `exit_status` | the exit status of a Process participant, or `null` |
| `signal` | the signal that ended a Process participant, or `null` |
| `virtual_time_ns` | the virtual time of the last Step sent to the Participant, or `null` before its first Step. For a Replay participant, the virtual time at which it published |
| `step_index` | the 0-based index of that Step among the Participant's Steps, or `null`; always `null` for a Native participant |
| `stderr_tail` | the last 20 lines that a Process participant wrote to stderr |

| `category` | Meaning |
| --- | --- |
| `manifest` | the Run was rejected before any Participant was stepped (exit `2`) |
| `spawn` | the runner could not start a Process participant. A call failed in the runner (`pipe`, `fcntl` on macOS, `fork`, `poll`) or in the child before exec (`setpgid`, `fcntl`, `dup2`, `chdir`, `sigaction`, `exec`). The message names the call and its system error, for example `exec failed: No such file or directory` |
| `protocol` | a Participant broke the Step protocol, for example a wrong `op`, a line that is not JSON, a `ready` line that is not a JSON object, a second response line for one request, or invalid base64 `data` |
| `timeout` | a Participant missed its response deadline (`--participant-timeout-ms`), or a Process participant did not exit within that bound after `shutdown`. `signal` gives the signal with which the runner ended it |
| `exit` | a Process participant exited or was killed by a signal before the runner shut it down, or exited non-zero or died on a signal that the runner did not send at shutdown |
| `guard` | a Participant exceeded a Step-protocol size guard |
| `participant` | a Participant reported its own failure (`fail`, or a failed test assertion) |
| `interrupted` | `sil-run` received a termination signal |
| `run` | any other Run failure. Examples are a full subscriber route, or a failed `poll` or `read` on the pipes of a Process participant. The message of a failed system call names the call and its system error, for example `participant 'controller': read stdout failed during Step 1 at virtual time 10000000 ns: Bad file descriptor`. When a Process participant published the Message, the report gives that Participant and its Step. When a Replay participant published the Message or could not read its Recording, the report gives that Participant and the Virtual time. Its `step_index` is `null` |

Compatibility notes:

- A command that cannot be executed was reported as `exit` with status `127`
  and no Step. Now it is a `spawn` failure that names `exec` and its system
  error.
- #432: a failed `read` on the pipes of a Process participant was reported as
  `exit`, although the child could still run. Now it is a `run` failure.
- A failed `poll`, or a failed `read` of stdout, while the runner waits for a
  Process participant to exit after `shutdown` was tried again or ignored.
  Now it is a `run` failure, for example `participant 'controller': read
  stdout failed during shutdown after Step 0 at virtual time 0 ns: Bad file
  descriptor`.

The runner reads the stderr of each Process participant through a pipe. It
writes what it reads to its own stderr unchanged, and keeps only the tail for
the report. The child's stderr is therefore a pipe, not a terminal. Reading it
does not change the Step protocol, the Clock shim or the Recording.

For a bounded CI wait, add the optional run-boundary guard:

```sh
sil-run manifest.json --participant-timeout-ms 5000 -o out.mcap
```

The value is a positive wall-clock duration in milliseconds. It applies
independently to each Process participant's complete exchange of a request and
its `ready` or `step_done` response. The deadline starts before the runner
writes the request, so it also bounds a write to a child that stops reading its
stdin. A missed deadline is a Run failure (exit 1), not a Manifest
change: the option is absent from the Manifest and its hash. Omitting it keeps
the existing unlimited-wait behavior.

The same bound applies to the wait for each Process participant to exit after
the `shutdown` line (#428). A participant that is still running when it
expires fails the Run with category `timeout`. Without the option, the runner
waits until the participant exits.

Compatibility (#428): before, the runner gave about 2 s and then reported the
signal that it sent as category `exit`. A configured bound of less than 2 s
now also applies after `shutdown`. A participant that needs more time than
that bound to exit, but less than about 2 s, passed before and now fails with
category `timeout`. [The Step protocol](step-protocol.md)
gives the full compatibility note.

To hold a debugger stop in one Process participant without a deadline failure,
start the Run with `sil-run-diagnostics` and name that participant (#367):

```sh
sil-run-diagnostics manifest.json --participant-timeout-ms 5000 \
  --hold-deadline controller --launch-wrapper controller ./gdb-wrapper.sh
```

- The named participant has no Response deadline, for `ready` and for every
  `step_done`. Every other Process participant keeps
  `--participant-timeout-ms`, so a hang there still fails the Run (exit 1).
- The name must be a Process participant of the Manifest, else exit 2. One
  FMU importer group is one Process participant.
- A Native participant has no Response deadline. A stop in it halts the
  whole runner. During that stop, no deadline can detect a hang in another
  participant.
- The runner waits for one Process participant at a time. Thus a hang in
  another participant fails the Run only after the held stop ends.
- The hold composes with `--launch-wrapper` for the same participant and
  with the Clock shim. The shim keeps the Virtual time of the stop; a hold
  does not change Virtual time.
- The option is diagnostics-only; `sil-run` rejects it (exit 2). The
  Manifest, its hash, the Step protocol and the Recording do not change.
- The report's `configuration.held_deadline_participant` names the
  participant. The wall times of that Run are not performance evidence.

The determinism check takes the same option and hands it to both of the runs
it compares, so a stalled participant fails the check instead of hanging it:

```sh
sil check manifest.json --participant-timeout-ms 5000
```

The check then reports the run's own exit code and diagnostic — a missed
deadline is a run failure (exit 1), not a determinism violation. The
recorded bytes of a run that answers in time are the same either way, so a
bounded check and an unbounded one report the same digest.

On a violation, the check reports the first difference between the two
Recordings. It compares them in this order:

1. The metadata records.
2. The Channel list, then the Schema of each Channel.
3. The Messages in stored order: Channel, virtual time and payload bytes.

The first difference names its kind (`metadata`, `channels`, `schema`,
`message`, `bytes` or `unreadable`). A `message` difference names the
Channel, the virtual time (`t_ns`) and the Message index in stored order. A
`bytes` difference means that the Recordings differ, but not in the metadata,
Channels, Schemas or Messages. The check reports only the first difference.
For a `message` difference, `run1` and `run2` give the SHA-256 of each
payload, not the payload.

`--keep DIR` keeps both Recordings in `DIR` as `run1.mcap` and `run2.mcap`.
Then read the different Message with `sil recording show DIR/run1.mcap
--channel NAME --from T --to T+1`. Without `--keep`, the check deletes the
Recordings.

`--json` writes the `sil_check_report` (version 1) to stdout. It holds:

- `verdict`: `deterministic` or `violation`.
- `runs`: the SHA-256 of each Recording, and its kept path (null without
  `--keep`).
- `first_difference`: null when the Recordings are bit-identical.
- `record_modes`: `{"digest": [...], "off": [...]}`, the Channels that the
  check compares only by the SHA-256 of their payload, or not at all
  ([record modes](channels.md#record-modes)). It is null when the Recording cannot be
  read. The text output adds one line for each non-empty list.

```sh
sil check manifest.json --keep check-out --json
```

A Run that fails writes no report. The check then gives the exit code and
the diagnostic of that Run, as before. The exit codes are: `0` deterministic,
`3` violation, `2` when `DIR` cannot be made, and the exit code of a Run that
fails.

The pytest helper takes the same option as a keyword. Install the `sil` wheel
into the test environment, then give the helper the runner path:

```python
from sil.testing import run_simulation

def test_regression(tmp_path):
    result = run_simulation(
        build_manifest(),               # your sil.manifest.Manifest
        runner="/opt/sil/bin/sil-run",
        workdir=tmp_path,
        participant_timeout_ms=5000,
    )
    assert result.messages("ticks")
```

The helper forwards the value unchanged as `--participant-timeout-ms`. It
accepts only an `int` from 1 to 2^63−1 and raises `TypeError` or `ValueError`
before it starts the run. A missed deadline raises `RunFailure` with
`exit_code` 1 and the runner diagnostic as its message. The runner stops the
participant and its descendants at Run shutdown, as for a direct `sil-run`.
When you omit the keyword, the wait stays unlimited and the Manifest hash, exit
codes, and Recording bytes do not change.

The deadline is not a bound on the whole job. It covers only the exchange of
each request and response of each Process participant. Native participants run in the runner process, so
a Native callback that does not return is not bounded by this option. Give the
CI job its own overall timeout (for example `timeout-minutes` in GitHub
Actions). That timeout bounds this case and all other waits.
