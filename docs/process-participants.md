# Process participants

[Documentation index](README.md) · [Running simulations](running.md)

## Process participant command

Before the Run starts, `sil-run` finds the first word of each Process
participant command:

- For a bare name, such as `python3`, `sil-run` searches its own `PATH`.
- For a relative path with a `/`, `sil-run` starts from the directory of the
  Manifest.
- `sil-run` uses an absolute path as it is.

The runner starts the file that it found. The provenance side-car records the
command with the path of that file. The side-car also records the SHA-256 of
the file after symbolic links. For a venv `python3`, that file is the base
interpreter. The runner does not search `PATH` for the other arguments. A later
argument with a `/` that names a file in the Manifest directory, such as
`./data.csv`, is replaced by the absolute path of that file, and the side-car
records that path. A bare word, such as `data.csv`, reaches the participant
unchanged.

The runner starts the file with `execve`. When the first word is still a bare
name at that time, for example the program of a `sil-run-diagnostics` launch
wrapper, the runner searches the `PATH` of the child's environment before it
starts the child. The rules are the rules of `execvp`: each `PATH` entry in
order, an empty entry for the working directory, and the system default path
when `PATH` is not set. A file that the system cannot execute directly
(`ENOEXEC`) runs under `/bin/sh`. Compatibility (#430): the child called
`execvp` before. The search and the started file do not change. Only the
search now occurs before `fork`, because `execvp` is not async-signal-safe.

In `full` mode, `sil-run` digests each distinct input file once for each Run.
Participants that name the same file, directly or through a symbolic link, share
one digest. Each Run starts a new digest pass, so a file that changed between
Runs gets a new digest. In `external` mode, `sil-run` digests no input file.

Because of this, the environment of `sil-run` decides which file a bare name
starts. The ACC example uses `python3 -m sil.participant ...`. If the
environment that has `sil` installed is not active, a different `python3`
starts. Then a Participant fails, for example:

```text
No module named 'sil'
sil-run: participant 'controller' exited unexpectedly
```

To correct this, activate that environment. Then start the Run again. You can
also put the `bin` directory of the environment first on `PATH`.

For a Manifest that you write, select one of the two forms:

| Command | Manifest hash | Provenance side-car |
| --- | --- | --- |
| Bare name (`python3`) | Does not change between machines or environments. | Records the file that `PATH` gave. |
| Absolute path (`/opt/venv/bin/python3`) | Changes with the path. The Manifest is tied to one installation. | Records that path. |

Use a bare name if the same Manifest must run from source and from an
installed wheel, or on more than one machine. The ACC example does this. Use
an absolute path if the Manifest must not depend on `PATH`. The Manifest hash
does not identify the interpreter in either form. The side-car identifies the
interpreter, but not the modules that it imports.

## Process participant descendants

Each Process participant becomes the leader of its own process group before it
starts. At Run shutdown, the kernel gives the group the normal SIGTERM grace
period and escalates the group to SIGKILL if needed, including when the direct
child has already exited. This bounds the lifetime of cooperative descendants
and releases the participant's Run working directory, Arenas, and protocol
resources with the Run.

The group is a lifetime boundary, not a sandbox: it adds no CPU or memory
quota, syscall filter, namespace, or protection against a descendant that
deliberately escapes the group. Use the [container Run](container.md#run-one-manifest-in-a-linux-container)
(issue #115) for stronger isolation.

SIGINT, SIGHUP, and SIGTERM interrupt the Run through the same failure and
group-cleanup path, so terminal or service shutdown does not orphan
participants.

The runner also has independent Step-protocol resource guards:

```sh
sil-run manifest.json \
  --max-protocol-line-bytes 16777216 \
  --max-step-output-messages 1024 \
  --max-step-inline-payload-bytes 67108864 \
  -o out.mcap
```

These positive `size_t` values default to 16 MiB per response line, 1,024
output Messages per Step, and 64 MiB of decoded inline payload per Step. They
are run-boundary arguments, not Manifest data: a Run that stays within them
has the same Manifest hash and Recording bytes. An over-limit Process
participant causes a Run failure (exit 1).

`--max-protocol-line-bytes` is the one to turn down for a tighter memory
ceiling. It bounds the read buffer exactly, but the kernel parses a line that
stays inside it before it can count that line's outputs, and the kernel's
peak resident memory runs to 13-16 times the line limit in the worst case. The inline
payload of a Step is capped at three quarters of the line limit by base64
expansion, so `--max-step-inline-payload-bytes` only bites once the line limit
is raised. [docs/step-protocol.md](step-protocol.md) has the detail.

## Virtual clock shim for opaque POSIX vECUs

An out-of-process participant is expected to derive time from the `step(t, Δt)`
protocol and never read the wall clock. Opaque binaries you cannot change often
break that rule — they call `clock_gettime`, `gettimeofday`, `time`, or sleep.
The **clock shim** makes such a participant deterministic without touching it:
preload a small library that answers every POSIX wall-clock read from virtual
time.

Opt a process participant in per participant via the manifest `shim` flag, and
set the run's realtime `epoch_ns` (calendar time, ns since 1970) that
realtime-class reads are offset from. `epoch_ns + duration_ns` must not exceed
2^64 − 1, so that the end instant of the Run fits in the 64-bit realtime
clock. `sil-run` and `sil manifest validate` reject a Manifest whose end
instant does not fit as a Manifest error (exit 2) that names both keys.
Compatibility (#434): each Step time is less than `duration_ns`, so the clock
wraps to 1970 only when `epoch_ns` plus the time of a Step is 2^64 or more.
Thus the check also rejects some Manifests that ran without a wrap before:
those where `epoch_ns + duration_ns` is 2^64 or more, but `epoch_ns` plus the
time of the last Step is less than 2^64. For example, at the first rejected
value, `epoch_ns + duration_ns` = 2^64, every Step time still fits. Every
Manifest whose end instant fits, with or without `epoch_ns`, is unchanged, and
so is its hash:

```python
m = Manifest(duration_ns=30_000_000, epoch_ns=1_700_000_000_000_000_000)
m.add_channel("readings", schema="toy.Counter")
m.add_process(
    "vecu",
    command=[sys.executable, "./vecu.py"],
    step_period_ns=10_000_000,
    publishes=["readings"],
    shim=True,           # this participant sees virtual time; others do not
    sleep="reject",      # default: fail sleeps instead of faking them
)
```

Inside a shimmed child, per step at virtual time `t`:

- monotonic-class reads (`CLOCK_MONOTONIC`, `CLOCK_BOOTTIME` and their raw,
  coarse and approximate variants) return `t` — nanoseconds from run start;
- realtime-class reads (`CLOCK_REALTIME` and its variants, `gettimeofday`,
  `time`) return `epoch_ns + t`;
- `clock_getres` reports 1 ns for those IDs;
- **every other clock ID passes through to the real libc** — the CPU-time IDs
  (`CLOCK_PROCESS_CPUTIME_ID`, `CLOCK_THREAD_CPUTIME_ID`), which measure
  consumed CPU rather than elapsed wall time, and any ID the shim does not
  name, which has no known class to answer from. A participant that profiles
  itself with a CPU clock reads real CPU time and is not deterministic;
- **virtualized reads are frozen within a step** — every such read during one
  step returns the same value; time advances only between steps.

Because a step's time is frozen and the kernel waits for the step response, no
sleep can wait for the clock to move — it would deadlock against the only thing
that could move it. The `sleep` policy decides what a sleep call says instead:

| `sleep` | The sleep family does | Use it for |
| --- | --- | --- |
| `"reject"` (default) | fails with `ENOSYS` | new manifests: a retry loop ends instead of spinning the CPU for the rest of the step |
| `"immediate"` | returns success, as if the whole duration had elapsed | code that treats a failed sleep as fatal, and manifests written before the policy existed |

`sleep()` is the exception: POSIX gives it no error return, so `reject` reports
the full duration as unslept and sets `ENOSYS` for callers that check it. An
older manifest with no `sleep` field keeps `"immediate"`, so its hash and its
behavior are both unchanged.

The shim applies **per participant**: a shimmed vECU and ordinary unshimmed
participants coexist in one manifest and one run. `shim`, `sleep`, `threads`
and `epoch_ns` are all hashed into the manifest (they change output), so shimmed
and unshimmed variants of a run never collide under hash-based caching, and two
shimmed runs
started at different wall-clock times still produce bit-identical MCAPs — run
`sil check` on a shimmed manifest to prove it.

**Boundaries (out of scope, documented):** statically linked binaries and code
that reads the clock via direct syscalls or the vDSO bypass the preload and are
not virtualized. The shim answers only the calls listed above; the rest of the
participant must still behave deterministically.

The shim also does not cover **native participants**. The runner preloads the
shim only into process participant children. A native library runs in the
kernel's own process, so its clock reads and sleeps use real time. Do not
preload the shim into the runner: it freezes the runner's own deadline clock.
[When the Clock shim applies](library.md#when-the-clock-shim-applies) gives the
reason and the alternative.

### Thread creation diagnostics

A vECU can start worker, timer or condition-variable threads. Under frozen
Virtual time, these threads often fail:

- A timer thread fails on its sleeps, or spins on them.
- A worker that finishes after the Step response publishes nothing, or
  publishes in a later Step.

A failed determinism check tells you that the Run is different. It does not
tell you the cause. The `threads` policy makes thread creation by a shimmed
participant visible:

```python
m.add_process(
    "vecu",
    command=["./vecu"],
    step_period_ns=10_000_000,
    shim=True,
    threads="report",    # default "allow"
)
```

| `threads` | `pthread_create` does | Use it for |
| --- | --- | --- |
| `"allow"` (default) | starts the thread; nothing is reported | normal runs |
| `"report"` | starts the thread; the shim writes one stderr line for each successful creation | finding out whether, and at which Step, a vECU starts threads |
| `"reject"` | returns `EAGAIN` and does not start the thread | checking whether a vECU runs without its threads |

A `report` line has this form, with the Virtual time at which the call began
(`0` before the first Step, for example during initialization):

```text
sil clock shim: thread created at virtual time 10000000 ns
```

The line goes to the participant's stderr, never to the protocol stdout. It has
no pointers, OS thread IDs or wall time. The lines of threads created
concurrently can come in any order.

`reject` returns `EAGAIN` as the `pthread_create` return code and leaves
`errno` alone. It does not stop the Run: the participant decides what to do
with the error. A participant that retries forever is still stopped by the
Response deadline.

`threads` is valid only on a Process participant with `shim` enabled; on any
other participant, without the shim, or with another value it is a Manifest
error (exit 2). The builder omits the default `"allow"`, so a Manifest written
before the field existed keeps its bytes and hash. A hand-written explicit
`"allow"` is accepted and hashed as written.

**Boundaries:** the policy observes only the `pthread_create` calls that the
preload intercepts, not every thread. These are outside its coverage:

- statically linked binaries;
- threads started with a direct `clone` system call or another call that does
  not go through `pthread_create`;
- threads started before the shim loads, for example from another library's
  load-time constructor;
- what a thread does after it starts: a `report` line names only its creation;
- how an opaque runtime uses its threads.

The policy is detection only. It does not count threads, serialize or schedule
them, diagnose races, or make a participant deterministic. A `report` line does
not prove that the thread caused a determinism violation. Internal determinism
stays the participant author's responsibility ([DESIGN.md](../DESIGN.md)).
