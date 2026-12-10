# Step protocol

This is the normative specification for the line-based contract between the
kernel and a process participant. Each line is one JSON object, and the child
must keep stdout reserved for protocol lines. The participant-facing API does
not expose the selected transport.

## Step client for C and C++

Two child endpoints implement this protocol. A Python participant uses
`sil.participant.run`. A C or C++ participant links the Step client: the
header `include/sil/step_client.h` and the static library
`libsil_step_client.a` of the native archive. Both endpoints pass the same
conformance cases, and the same Manifest shape gives the same Recording with
each endpoint. The client writes the protocol lines, base64 and `fail`
classes. The participant gives an `on_init` and an `on_step` callback and
gets raw payload bytes. The client does not decode Schema fields: copy the
bytes into the struct that `silschema` generates. A C++ program includes the
header directly; it declares `extern "C"`. The client carries inline and
Arena-backed (`transport: "shm"`) Channels with protocol 1 and 2 (see
[Shared-memory payloads](#shared-memory-payloads)). The example is
`examples/step-client/` (`sil examples`).

This version answers `ready` with protocol 1 and carries inline payloads
only. It answers an `init` line that declares a Channel with
`transport: "shm"` with `fail`, which is a Manifest error (exit 2). The
client is for correctness and integration effort. It is not a transport
optimization and it claims no performance figure. It answers the "ship or
document" side question of
[#125](https://github.com/Stevie1704/sil/issues/125); the measurement gate
of #125 does not change.

## Line shapes

The kernel starts a participant with:

```json
{"op":"init","name":"sink","protocol":2,"channels":{"payload":{"schema":"big.Payload","direction":"in","transport":"shm","shm_path":"/tmp/sil_arena_x","shm_capacity":1048576,"shm_slots":2}},"schemas":{"big.Payload":{"fields":[]}}}
```

Before starting the process participants, the kernel creates the Run working
directory beneath the runner's invocation directory. Each child starts in its
own directory beneath that root. The kernel removes the complete tree after
reaping the children, whether the Run passes or fails. Generated directory
names are runtime state: they are absent from the Manifest, its hash, and the
init line.

The child gets three descriptors from the runner: stdin, stdout and stderr.
All descriptors that the runner holds while it starts a participant close on
exec. This includes the descriptors that the runner opens and the descriptors
above stderr that the runner inherits from the process that started it: the
runner marks the inherited ones close-on-exec at start. Thus the child does
not get the Recording, the pipes of other participants, the Arena and
clock-region files, the diagnostics outputs, or the `scopes/events.bin` of a
`sil profile --collector scopes` capture. The child opens an Arena or the
clock region by its path. Compatibility: this document never offered a
descriptor that the runner inherits, so a conforming participant does not
use one.

The child gets these three descriptors also when the runner itself starts
with stdin, stdout or stderr closed. The runner then opens `/dev/null` on each
closed one at start, so its own output cannot go into the Recording or a pipe.
The child starts with the default `SIGPIPE` disposition, although the runner
ignores `SIGPIPE`. The runner leaves the other signal dispositions as they
are.

Compatibility: the protocol lines do not change. Before, a child started with
`SIGPIPE` ignored, so a write to a closed pipe gave `EPIPE`. Now the default
disposition ends the child instead. In a Run that passes, the runner reads
the child's stdout and stderr until it reaps the child. Thus a conforming
participant cannot get `SIGPIPE` from the runner's pipes. After a Run
failure, the runner can close these pipes first. A child that still writes
can then end by `SIGPIPE`, but the Run has failed already. A participant that
writes to another pipe, for example into `head`, now ends as its author
expects. Python participants do not change: Python ignores `SIGPIPE` itself.

Changing directory must not strand commands written for the earlier launch
contract. Before the fork, the kernel resolves each command word that names a
path against the Manifest directory. A word names a path when it contains a
`/`, for example `./x` or `dir/x`. The kernel always resolves `command[0]` when
it names a path. A bare executable name uses `PATH`. A later argument is
resolved only when it names a path and an entry of that name exists. A bare
word is never resolved. Other relative arguments stay unchanged and are
therefore interpreted by the participant from its private directory; this is
where a relative output path naturally creates Run-scoped state.

### Command path decision

A later argument with no existing entry stays relative, so a relative output
path is created in the participant's own directory. `command[0]` has no such
case: a missing path there is a Manifest error. The kernel must decide which
later arguments it changes. Three options were considered:

| Option | Effect | Cost |
| --- | --- | --- |
| Resolve only words that name a path (chosen) | A bare word is never changed. The rule matches `command[0]`. | A Manifest that names a file beside it writes `./file`. |
| Resolve only regular files | A directory is no longer changed. A bare word that equals a file name is still changed. | A bare Channel name or mode word that matches a file is still rewritten. |
| Mark path arguments in the Manifest | Nothing is guessed. | The Manifest format changes. |

The provenance side-car digests each regular file that a later argument names
with a path. A directory is not digested, and a bare word is not digested.

A path argument depends on the Manifest directory. Adding or removing a file
that a path argument names changes the command. The Manifest hash does not
cover that directory. A Manifest that names a file beside it must write
`./file`.

That resolution covers the command line, which the kernel builds. It does not
cover the environment, which the child inherits unchanged apart from the shim
and clock-region variables the kernel sets itself — and those the kernel
resolves in the parent, so the values it passes are already absolute. A
relative entry the caller put in `PYTHONPATH`, `LD_LIBRARY_PATH`, or any other
variable is therefore resolved from the participant's own directory rather than
from the runner's invocation directory. Make such entries absolute. The kernel
does not rewrite them: it would have to know which variables of which language
name a search path, and it knows neither.

`channels` contains the participant's declared inputs and outputs. Every entry
has `schema` and `direction` (`"in"` or `"out"`). A shared-memory entry also
has `transport: "shm"`, `shm_path`, `shm_capacity` (payload bytes per slot),
and `shm_slots`. The `schemas` object contains the canonical schema declarations
referenced by those entries.

`protocol` is 2 when any shared-memory Channel in this participant's contract
declares more than one slot; otherwise it is 1. Protocol 2 adds indexed Arena
slots.

The child acknowledges initialization:

```json
{"op":"ready","protocol":2}
```

Or it rejects initialization:

```json
{"op":"fail","reason":"..."}
```

If the participant's own initialization work fails after it has accepted the
contract, it may mark that failure as a Run failure:

```json
{"op":"fail","failure":"run","reason":"..."}
```

A child that cannot honour the contract the `init` line describes answers
`fail` instead of `ready` and exits. Without `failure: "run"`, the kernel
treats that as a Manifest error and exits with status 2 before any
participant is stepped, because a Manifest that names a participant it cannot
initialize is wrong, rather than a Run that went wrong. A participant that
accepts the contract but then reports its own initialization failure with
`failure: "run"` exits with status 1. This lets an imported FMU preserve an
FMI diagnostic instead of turning it into a generic child-exited message.

Only that deliberate line is a Manifest error. Any other answer to
`init`, and a child that dies while initializing without answering at all,
stays a run failure — a participant that breaks on the way up is not a bad
Manifest. An answer that is not a JSON object, or that has an `op`, `reason`
or `failure` that is not a string, is a `protocol` failure (exit 1).

The run boundary may be given `--participant-timeout-ms N`. When present, the
kernel gives each Process participant an independent `N`-millisecond,
wall-clock deadline for the complete exchange of `init` and `ready`. The
deadline starts before the kernel writes the `init` request, so it covers the
write of the request and the wait for the response. It is not extended by
receiving only a partial response line. A missed initialization deadline is a
Run failure (exit
1) naming the participant and initialization phase. Without the option, the
wait remains unlimited for compatibility.

Before `init`, the kernel waits for the child to start its program (`exec`).
A child can stop before `exec`, for example on a job-control signal. The
same `N`-millisecond bound applies to this wait. When it expires, the kernel
kills the child, and the Run fails with category `timeout` and the message
`participant 'x': timeout waiting for exec during initialization`. A
termination signal to the runner ends this wait with category `interrupted`.
Without the option, only a termination signal ends it. Compatibility: before,
the kernel waited for `exec` without a limit and did not see a termination
signal during this wait.

The child echoes the highest offered protocol it supports. An absent
`ready.protocol` means 1. If a child answers 1 (or omits the field) to an offer
of 2, the kernel uses only slot zero and applies the established inline fallback
after the first Message. Because the Transport is an optimization, this changes
neither participant-visible payloads nor Run semantics.

For each activation, the kernel sends:

```json
{"op":"step","t":10000000,"dt":10000000,"in":[{"ch":"payload","t":0,"data":"..."}]}
```

`t` and `dt` are virtual nanoseconds. `in` is the complete input set for the
activation, in global publish order. Each input has its channel (`ch`), its
publish time (`t`), and exactly one payload representation:

- `data` is the base64-encoded inline representation.
- `shm_slot` and `shm_seq` name an Arena slot and its freshness sequence.
  Protocol-1 lines may omit `shm_slot`, which means slot zero.

The child responds with either:

```json
{"op":"step_done","out":[{"ch":"mirror","data":"..."}]}
```

or:

```json
{"op":"fail","reason":"..."}
```

`out` preserves the participant's output order. Each output has `ch` and
exactly one of `data` or `shm_seq`; `shm_slot` accompanies `shm_seq` under
protocol 2. The representation present on the line is authoritative. A child
failure at Step time is a run failure, not a Manifest error; only a `fail`
answering `init` is a Manifest error.

### One response line per request

The child writes exactly one line for each `init` and each `step` request, and
no line for `shutdown`. The kernel checks this rule at two points:

- When it reads a response line, the kernel checks that no byte follows that
  line in the same read. The line limit (`--max-protocol-line-bytes`) applies
  only to the response line. Extra data of any length is a `protocol`
  failure, not a `guard` failure.
- Before it writes the next request (`step` or `shutdown`), the kernel checks
  without a wait that stdout has no data.

Data at one of these points is a `protocol` failure (exit 1). The diagnostic
names the participant and the request whose response had the extra data, for
example `participant 'x': extra data after the step_done response of Step 4
at virtual time 40000000 ns`, or `extra data after the ready response during
initialization`. The failure report gives that Step in `step_index` and
`virtual_time_ns`. The kernel publishes no output of a Step whose response
had extra data in the same read.

Limit: without sequence numbers, the kernel cannot find a stray line that
arrives after its check and before the real answer. It reads that line as the
answer to the next request. Thus stdout stays reserved for protocol lines.
Write logs and debug output to stderr.

### Inline base64

`data` is RFC 4648 base64 with the standard alphabet (`A-Z`, `a-z`, `0-9`,
`+`, `/`). Padding with `=` is optional. When padding is present, it is one or
two `=` at the end, and it completes the last group of 4 characters. The
kernel rejects these forms as a `protocol` failure that names the
participant, the Channel and the Step:

- a `=` that is not at the end, or any character after the padding;
- more than two `=`;
- padding that does not end a group of 4 characters;
- a length without padding that leaves one character in the last group
  (length mod 4 is 1).

`QUFB`, `QUE=`, `QUE`, `QQ==` and `QQ` are valid. `QUFB=junk`, `QQ=Q`, `Q===`
and `QUFBQ` are not.

The kernel checks this form before it applies the inline byte budget
(`--max-step-inline-payload-bytes`). Thus malformed base64 is a `protocol`
failure that names the Channel, also when its decoded size is above the
budget.

Compatibility: these two rules (framing and base64) apply from the release
after v0.4.0 on. Earlier kernels read a second line as the answer to the next
request, and stopped base64 decoding at the first `=`. A conforming participant
writes one line per request and standard base64, so it is not affected. The
kernel's own `data` encoding does not change, and the Recording of a valid Run
does not change.

Compatibility (PR #455 review): extra data after a response line in the same
read that was longer than the line limit was a `guard` failure. Now it is a
`protocol` failure that names the Step. Base64 data with a `=` inside it and
a decoded size above the inline byte budget was a `guard` failure. Now it is
a `protocol` failure that names the Channel.

The same `--participant-timeout-ms N` deadline starts anew before the kernel
writes every `step` request. It covers the write of the request and the
complete wait for its `step_done` response. A `step` line can be larger than
the pipe buffer. Then the kernel waits for space in the pipe under the same
deadline. Thus a child that stops reading its stdin cannot hold the kernel in
the write. The deadline is a wall-clock guard: partial line reads and partial
writes do not reset it, and it is independent of the Step's virtual time. A
missed deadline is a Run failure (exit 1) whose diagnostic names the Process
participant, the Step phase, and that Step's virtual time. The kernel reports
the same failure when it has not written the complete `step` line. The option
is a run-boundary argument, not Manifest data, so it does not change the
Manifest hash, protocol messages, or Recording bytes of a Run that completes
before all deadlines.

Without the option, the write and the wait have no limit. SIGINT, SIGTERM, and
SIGHUP end the Run (exit 1), also while the kernel waits to write a `step` line
that the child does not read.

The run boundary also supplies three resource guards for every Process
participant. Their defaults are deliberately above the payloads used by the
examples and routing benchmark:

| argument | default | measured value |
| --- | ---: | --- |
| `--max-protocol-line-bytes N` | `16 MiB` (`16777216`) | response-line bytes, excluding the terminating newline |
| `--max-step-output-messages N` | `1024` | entries in one `step_done.out` array |
| `--max-step-inline-payload-bytes N` | `64 MiB` (`67108864`) | decoded bytes in that Step's inline `data` fields |

Each `N` must be a positive integer representable as the runner's `size_t`.
The line limit is enforced while reading, before the kernel appends bytes to
the response buffer, and applies to both `ready` and every `step_done`
response. The output-Message limit is checked before any output is decoded.
The inline-payload limit is checked against the decoded bytes before any
output reaches the Engine. A Message represented by `shm_seq` (and its Arena
descriptor) is not charged to the inline-payload limit; an inline fallback on
an Arena-backed Channel is charged.

The guards are configured separately but they are not independent of each
other. Every inline byte of a Step arrives base64-encoded inside that Step's
one response line, so the inline payload of a Step can never exceed three
quarters of the line limit: at the default line limit the inline budget is
capped at 12 MiB whatever `--max-step-inline-payload-bytes` says. The
inline-payload guard therefore does nothing at the shipped defaults. It exists
for the deployment that raises `--max-protocol-line-bytes`, where it bounds
decoded payload independently of how much encoded text the line may carry.

Exceeding one of these limits is a Run failure (exit 1), never a Manifest
error or a successful determinism check. The diagnostic names the Process
participant, the limit, its configured value, and the observed value; a Step
diagnostic also names the Step's virtual time. For a line-length failure the
observed value is how many bytes the kernel had buffered for that line when
the guard tripped, not the length of the line the participant meant to send:
the kernel stops reading at the limit and never learns the rest. It is a
lower bound, and it varies with how the child's output is chunked into pipe
reads. The child is terminated and reaped through the normal
SIGTERM-to-SIGKILL path, and the existing Mapped region, Run working
directory, and partial-Recording lifetime behavior remains in force.

### What the guards bound, and what they do not

The line limit bounds the read buffer exactly: the kernel inspects each chunk
before appending it, so the buffer never grows past the limit while a child
withholds the newline. It does not bound the parsed form of a line that stays
inside it. A line is parsed into a JSON document before the output-Message
count can be checked, and that document costs a multiple of the line's bytes.
The worst case is a line packed with the smallest legal `out` entries. The
kernel process alone, measured through `sil-run-instrumented`, peaks at 12.8
to 16.4 times the line limit across limits from 1 MiB to 16 MiB — 205 MiB at
the 16 MiB default — before the count guard trips. Peak memory is therefore
linear in `--max-protocol-line-bytes`, and that argument is the one to lower
when a Run must hold a tighter memory ceiling. A line carrying large payloads
rather than many small entries costs far less, because the cost is per JSON
node, not per byte. Those figures are observational, in the sense
`kernel/src/copy_counters.hpp` gives the word: they are measurements of one
machine, not thresholds the test suite asserts.

These are operational Run-boundary arguments. They are not Manifest fields,
do not affect virtual time or the Manifest hash, and cannot change the
Recording of a Run that stays within them. Omitting an argument selects its
documented default.

After the run, the kernel sends:

```json
{"op":"shutdown"}
```

The child exits without another protocol response. Its exit status is still
read: a child that exits nonzero, or dies on a signal, fails the Run with
status 1 even though every Step succeeded, because work a participant only
finishes at shutdown can fail there.

The kernel waits for the direct child to exit. With `--participant-timeout-ms
N`, the wait is `N` milliseconds of wall-clock time. It starts before the
kernel writes the `shutdown` line. Without the option, and for a participant
that `--hold-deadline` names, the wait has no limit, as for `init` and `step`.
During the wait, the kernel keeps the child's stdout open. It reads and
discards each byte that the child writes after `shutdown`, so such a write
never gets `EPIPE`. It keeps reading stderr too. A termination signal to the
runner ends the wait with category `interrupted`. When the bound expires, the
kernel sends SIGTERM to the child, then SIGKILL if the child does not exit.
That Run fails with category `timeout`. The failure report names the
participant, its last Step, and the signal that ended it. A child that exits
nonzero, or dies on a signal that the kernel did not send, stays category
`exit`. The kernel reads stdout one time for each `poll` that shows data, so a
child that writes and keeps stdout open cannot stop the wait. A failed `poll`,
or a failed `read` of stdout, ends the wait at once. The kernel then ends the
child as for an expired bound, and the Run fails with category `run`. The
message names the call and its system error, for example `participant 'x':
read stdout failed during shutdown after Step 9 at virtual time 9 ns: Bad
file descriptor`.

Compatibility (#428): before, the kernel closed stdout at once and gave the
child about 2 s, then sent SIGTERM, and reported that signal as category
`exit`. Without `--participant-timeout-ms`, or with a bound of 2 s or more,
a conforming participant that exits within 2 s behaves as before. With a
bound of less than 2 s, the bound applies, not the old grace: a participant
that exits within about 2 s after `shutdown` but after the bound passed
before, and now fails with category `timeout`. Give a bound that is longer
than the shutdown time of each participant. A slower participant that failed
before now passes. Without
`--participant-timeout-ms`, a participant that never exits now hangs the Run,
as a hung Step does, instead of failing after about 3 s. A failed `poll` or
`read` during the wait was tried again or ignored; now it fails the Run with
category `run`.

On a failure path, for example after a missed Step deadline or an unexpected
exit, the Run already failed: the child gets a short fixed grace, then
SIGTERM, then SIGKILL. The child becomes
the leader of a private process group before `exec`, so both signals address
the Process participant and its descendants. The kernel waits for that group
to drain during the bounded TERM/KILL grace periods even if the direct child
exits first, then releases the Run working directory, Arenas, and protocol
resources after reaping the direct child. The direct child's exit status
remains the one interpreted by the Run; descendants do not change it.

This process group is a lifetime boundary for cooperative descendants, not a
sandbox. It supplies no CPU or memory quota, syscall filter, namespace, or
protection against a descendant that deliberately escapes its group. Stronger
isolation belongs to the container Run described in issue #115.

The runner handles SIGINT, SIGHUP, and SIGTERM as Run interruptions. It stops
waiting at the next safe protocol or scheduler point, reports a Run failure,
and performs this same group teardown before releasing Run resources.

## Shared-memory payloads

An Arena contains `shm_slots` fixed-layout slots. Each slot repeats the original
single-slot layout: a header (`seq`, `len`) followed by `shm_capacity` payload
bytes. The stride is therefore `16 + shm_capacity` and the file is
`shm_slots * (16 + shm_capacity)` bytes. `shm_capacity` is the schema
`byte_size` rounded up to a multiple of 8, so every slot header is 8-byte
aligned. Use `shm_capacity` as given; do not derive it from the schema. A
Message's `len` must still equal the schema `byte_size`. Keeping slot zero
byte-compatible lets protocol-1 participants map only the original prefix of a
multi-slot Arena.

Releases up to v0.3.2 set `shm_capacity` to the Schema `byte_size` and
documented the storage as Schema-sized. A protocol-2 child that computes the
stride from the Schema `byte_size` therefore finds slot 1 and later at the
wrong offset when the `byte_size` is not a multiple of 8. A child that strides
by `16 + shm_capacity` reads both layouts correctly. A C or C++ child that
links the [Step client](#step-client-for-c-and-c) does not compute the
stride: the client maps the Arenas and uses `shm_capacity` as given. This is
the supported way to prevent the stride error.

The kernel owns the arena file. It creates and maps the file before it spawns
the child, so `shm_path` is valid from the `init` line onward, and it unlinks
the file when the run ends. A child maps the path during initialization and
must not expect it to exist after the run. A run that fails while mapping its
arenas unlinks the ones it already mapped, so a failed run leaves nothing in
the temp directory either.

Messages for one Arena-backed Channel fill slots from zero in Publish order.
Every Message after the declared slot count uses inline `data`. Slot allocation
resets only across a Step boundary: the kernel writes inputs, sends the Step
line, and waits for the response, so all input slots are free after the child
responds; likewise the child writes output slots before that response and the
kernel consumes them before the next Step. This applies independently to each
Channel, so inline and Arena-backed Channels may be mixed in one Step. Receivers
always inspect each Message's representation instead of inferring it from the
Channel declaration.

`seq` increases on every Arena write, across all slots. The receiver compares
the Message's `shm_seq` to the header in its named slot, distinguishing a slot
written for this Message from stale contents left by an earlier Step.

Inputs arrive already merged in global publish order; transport handling never
reorders them.

Arena creation or mapping failure is a Manifest/environment error and
exits with status 2 before the participant starts. The kernel reserves the
blocks of each Arena and of the clock region when it creates the file
(`posix_fallocate` on Linux, `fcntl(F_PREALLOCATE)` and `ftruncate` on macOS).
A macOS file system that does not support `F_PREALLOCATE` gets the blocks by
writes of zeros (`pwrite`). A temp file system without room for an Arena therefore fails at startup, and
the diagnostic names the failed call, the file and the system error, for
example `posix_fallocate failed for '/tmp/sil_arena_Ab12Cd': No space left on
device`. A clock region that cannot be created is a Run failure (exit 1) with
the same detail. Before #432 the file was sparse: on Linux a full file system
ended the runner with `SIGBUS` at the first write, with no diagnostic. On a
macOS file system without `F_PREALLOCATE`, the file stayed sparse until this
review fix (PR #455). The file
contents stay zero and the layout does not change, so the change is compatible
for a conforming child. A stale `shm_seq`, an arena
length beyond capacity, or a payload beyond capacity is a runtime failure and
exits with status 1. The diagnostics identify the participant and, where
applicable, the channel.
