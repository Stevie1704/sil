"""Scheduler trace cases, independent oracle and Recording reader (#404, #474).

The oracle combines periodic Activations and monotone Replay inputs over
Python integers. It does not share code with the runner's Slot selection,
overflow guard or Recording output (see `docs/scheduler-verification.md`).
"""

from __future__ import annotations

import json
import random
import struct
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from itertools import zip_longest
from pathlib import Path

from conftest import BUILD_DIR, ROOT, run_manifest
from mcap.reader import make_reader
from test_replay_bounded import tick, write_recording
from toys import toy_manifest

U64_MAX = 2**64 - 1
I32_MIN = -(2**31)
I32_MAX = 2**31 - 1

# The bound is on markers, not on timestamps: a case can use times near
# UINT64_MAX and still produce a short trace.
MAX_MARKERS = 400
# A broken scheduler that loops must fail with a message, not hang the suite.
RUN_TIMEOUT_S = 60

CORPUS_SEED = 404
CORPUS_SIZE = 48
MIXED_REPLAY_SIZE = 12

TRACE_STEP = ROOT / "tests" / "participants" / "trace_step.py"


@dataclass(frozen=True)
class Task:
    name: str
    period_ns: int
    offset_ns: int
    priority: int


@dataclass(frozen=True)
class NativeParticipant:
    name: str
    tasks: tuple[Task, ...]


@dataclass(frozen=True)
class ProcessParticipant:
    name: str
    step_period_ns: int
    priority: int


@dataclass(frozen=True)
class ReplayParticipant:
    name: str
    times_ns: tuple[int, ...]
    priority: int | None = None


@dataclass(frozen=True)
class Case:
    case_id: str
    duration_ns: int
    # Authoring order: the order the Manifest declares them in.
    participants: tuple[NativeParticipant | ProcessParticipant | ReplayParticipant, ...]

    def describe(self) -> str:
        return json.dumps(asdict(self), indent=2)


@dataclass(frozen=True)
class Entry:
    """One registered Task, Process Step or Replay participant."""

    participant: str
    schedule: Task | ReplayParticipant
    index: int


def registration_entries(case: Case) -> list[Entry]:
    """The entries in registration order, by the documented rules."""
    entries: list[Entry] = []
    for p in sorted(case.participants, key=lambda p: p.name.encode()):
        if isinstance(p, NativeParticipant):
            for t in p.tasks:
                entries.append(Entry(p.name, t, len(entries)))
        elif isinstance(p, ProcessParticipant):
            step = Task("step", p.step_period_ns, 0, p.priority)
            entries.append(Entry(p.name, step, len(entries)))
        else:
            entries.append(Entry(p.name, p, len(entries)))
    return entries


def marker_count(schedule: Task | ReplayParticipant, duration_ns: int) -> int:
    if isinstance(schedule, ReplayParticipant):
        return sum(t < duration_ns for t in schedule.times_ns)
    if schedule.offset_ns >= duration_ns:
        return 0
    return (duration_ns - 1 - schedule.offset_ns) // schedule.period_ns + 1


Marker = tuple[int, str, str]


def expected_trace(case: Case) -> list[Marker]:
    """The complete stored Publish order that the contract requires."""
    entries = registration_entries(case)
    total = sum(marker_count(e.schedule, case.duration_ns) for e in entries)
    assert total <= MAX_MARKERS, (
        f"case {case.case_id} has {total} markers, above the bound "
        f"{MAX_MARKERS}")
    keyed = []
    for e in entries:
        schedule = e.schedule
        if isinstance(schedule, ReplayParticipant):
            # An omitted priority precedes even the lowest signed priority.
            priority = (I32_MIN - 1 if schedule.priority is None
                        else schedule.priority)
            for i, t in enumerate(schedule.times_ns):
                if t < case.duration_ns:
                    keyed.append((t, priority, e.index, e.participant,
                                  f"message-{i}"))
        else:
            for k in range(marker_count(schedule, case.duration_ns)):
                t = schedule.offset_ns + k * schedule.period_ns
                keyed.append((t, schedule.priority, e.index, e.participant,
                              schedule.name))
    # Stable sorting preserves stored order within an equal-time burst.
    keyed.sort(key=lambda marker: marker[:3])
    return [(t, participant, marker) for t, _, _, participant, marker in keyed]


def channel_of(participant: str) -> str:
    return f"trace.{participant}"


def write_manifest(case: Case, path: Path) -> Path:
    """Write the case, with its Participants in authoring order.

    `Manifest.write` sorts the keys, so `sil-run` would never see the
    authoring order whose independence the trace must show.
    """
    m = toy_manifest(duration_ns=case.duration_ns)
    for p in case.participants:
        m.add_channel(channel_of(p.name), schema="toy.Counter")
    for p in case.participants:
        if isinstance(p, NativeParticipant):
            m.add_native(
                p.name,
                library=str(BUILD_DIR / "trace_tasks.silp"),
                config={
                    "channel": channel_of(p.name),
                    "duration_ns": case.duration_ns,
                    "tasks": [asdict(t) for t in p.tasks],
                },
                subscribes=[],
                publishes=[channel_of(p.name)],
            )
        elif isinstance(p, ReplayParticipant):
            channel = channel_of(p.name)
            recording = write_recording(path.parent / f"{channel}.mcap", [
                (channel, "toy.Counter", t, tick(t, i))
                for i, t in enumerate(p.times_ns)
            ])
            m.add_replay(p.name, recording=recording, channels=[channel],
                         priority=p.priority)
        else:
            m.add_process(
                p.name,
                command=[sys.executable, str(TRACE_STEP), channel_of(p.name),
                         str(case.duration_ns)],
                step_period_ns=p.step_period_ns,
                priority=p.priority,
                publishes=[channel_of(p.name)],
            )
    doc = m.to_doc()
    doc["participants"] = {p.name: doc["participants"][p.name]
                           for p in case.participants}
    path.write_text(json.dumps(doc, allow_nan=False))
    return path


def run_case(sil_run: Path, case: Case, workdir: Path):
    """Run the case through the ordinary `sil-run` path, with a time bound."""
    manifest = write_manifest(case, workdir / f"{case.case_id}.json")
    out = workdir / f"{case.case_id}.mcap"
    try:
        proc = run_manifest(sil_run, manifest, out, timeout=RUN_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        raise AssertionError(
            f"case {case.case_id}: sil-run did not finish in {RUN_TIMEOUT_S} s"
            f"\n{failure_context(case)}") from e
    assert proc.returncode == 0, (
        f"case {case.case_id}: sil-run exit {proc.returncode}\n{proc.stderr}"
        f"\n{failure_context(case)}")
    return out


def observed_trace(case: Case, mcap_path: Path) -> Iterator[Marker]:
    """Yield in stored Publish order so a later error cannot mask an earlier one."""
    by_channel = {channel_of(p.name): p for p in case.participants}
    with open(mcap_path, "rb") as f:
        messages = make_reader(f).iter_messages(log_time_order=False)
        for i, (_, channel, message) in enumerate(messages):
            p = by_channel[channel.topic]
            marker_ns, index = struct.unpack("<Qq", message.data)
            assert marker_ns == message.log_time, (
                f"case {case.case_id}: entry {i}: marker for "
                f"{marker_ns} ns was published at {message.log_time} ns"
                f"\n{failure_context(case)}")
            if isinstance(p, NativeParticipant):
                marker = p.tasks[index].name
            elif isinstance(p, ReplayParticipant):
                marker = f"message-{index}"
            else:
                marker = "step"
            yield message.log_time, p.name, marker


def failure_context(case: Case) -> str:
    """The rerun command and the input schedule, for a failure message."""
    return ("rerun: .venv/bin/python -m pytest tests/test_scheduler_trace.py "
            f"-k '{case.case_id}'"
            f"\ninput schedule:\n{case.describe()}")


def first_divergence(expected: Iterable[Marker],
                     observed: Iterable[Marker]) -> str | None:
    """Describe the first entry where two traces differ, or None."""
    for i, (want, got) in enumerate(zip_longest(expected, observed)):
        if got is None:
            return f"entry {i}: observed trace ends early, expected {want}"
        if want is None:
            return f"entry {i}: observed trace has an extra entry {got}"
        if want != got:
            return f"entry {i}: expected {want}, observed {got}"
    return None


def assert_same_trace(case: Case, expected: Iterable[Marker],
                      observed: Iterable[Marker]) -> None:
    divergence = first_divergence(expected, observed)
    assert divergence is None, (
        f"case {case.case_id}: sil-run trace differs from the contract at "
        f"{divergence}\n{failure_context(case)}")


# --- fixed edge cases and the generated corpus ---

def native(name: str, *tasks: tuple) -> NativeParticipant:
    return NativeParticipant(name, tuple(Task(*t) for t in tasks))


DEFAULT_REPLAY = Case("default-replay", 10, (
    ReplayParticipant("zulu", (0, 3, 3, 10, 11)),
    ProcessParticipant("alpha", 5, I32_MIN),
))


REPLAY_TIE = Case("replay-tie", 5, (
    ProcessParticipant("charlie", 5, 0),
    ReplayParticipant("bravo", (0, 0, 4, 5), priority=0),
    native("alpha", ("tick", 5, 0, 0)),
))


FIXED_CASES = (
    # Equal priorities across Participants: authored out of name order.
    Case("tie-across-participants", 30, (
        native("bravo", ("tick", 10, 0, 0)),
        native("alpha", ("tick", 10, 0, 0)),
        native("charlie", ("tick", 5, 0, 0)),
    )),
    # Equal priorities within one Native participant: the declared order is
    # not the name order.
    Case("tie-within-participant", 40, (
        native("solo", ("zulu", 10, 0, 0), ("alpha", 20, 0, 0),
               ("mike", 10, 0, 0)),
    )),
    Case("signed-priorities", 20, (
        native("bravo", ("low", 10, 0, -5), ("high", 10, 0, 7)),
        native("alpha", ("mid", 5, 0, 0), ("min", 10, 0, I32_MIN),
               ("max", 10, 0, I32_MAX)),
    )),
    Case("offsets-at-and-past-duration", 30, (
        native("alpha", ("at", 10, 30, 0), ("past", 10, 31, 0),
               ("last", 10, 29, 0)),
    )),
    # The next Activation after 15 lands exactly on the duration.
    Case("next-activation-at-duration", 30, (
        native("alpha", ("tick", 15, 0, 0)),
        native("bravo", ("tick", 10, 0, 1)),
    )),
    Case("activation-at-u64-max-minus-one", U64_MAX, (
        native("alpha", ("edge", U64_MAX - 1, U64_MAX - 1, 0),
               ("first", U64_MAX, 0, 0)),
    )),
    # 'aprod' overflows after 2^63; the others keep running past it.
    Case("overflow-while-others-continue", U64_MAX, (
        native("aprod", ("tick", 2**63, 0, 0)),
        native("acc", ("tick", 2**62, 0, 0), ("odd", 2**62, 2**62 - 1, 0)),
    )),
    Case("mixed-native-process", 50, (
        ProcessParticipant("plant", 10, 0),
        native("ecu", ("fast", 5, 0, 0), ("slow", 10, 0, -1)),
        ProcessParticipant("bus", 25, 0),
    )),
    DEFAULT_REPLAY,
    REPLAY_TIE,
)


_NAMES = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot")
_TASK_NAMES = ("tick", "zulu", "able", "mike", "baker")
_PRIORITIES = (-2, -1, 0, 0, 0, 1, 2, I32_MIN, I32_MAX)


def generated_case(index: int) -> Case:
    """One reproducible case. Each case has its own seed, so it reruns alone."""
    rng = random.Random(f"{CORPUS_SEED}:{index}")
    if rng.random() < 0.5:
        duration = rng.randint(20, 2_000)
    else:
        duration = rng.choice([
            U64_MAX,
            U64_MAX - rng.randint(0, 2**40),
            2**63 + rng.randint(0, 2**62),
        ])
    # Every period is at least `base`, so an entry has at most about 17
    # Activations whatever the magnitude of the times.
    base = max(1, duration // rng.randint(4, 16))

    def period() -> int:
        if rng.random() < 0.1:
            return U64_MAX - rng.randint(0, 3)
        return min(U64_MAX, base * rng.choice([1, 1, 2, 3, 4, 6])
                   + rng.choice([0, 0, 0, 1]))

    def offset() -> int:
        return min(U64_MAX, rng.choice([
            0, 0, base, 2 * base,
            rng.randint(0, duration - 1),
            duration,
            duration + rng.randint(1, base),
        ]))

    with_process = index % 6 == 0
    participants = []
    for i, name in enumerate(rng.sample(_NAMES, rng.randint(1, 4))):
        if with_process and i == 0:
            participants.append(
                ProcessParticipant(name, period(), rng.choice(_PRIORITIES)))
            continue
        task_names = rng.sample(_TASK_NAMES, rng.randint(1, 3))
        participants.append(NativeParticipant(name, tuple(
            Task(t, period(), offset(), rng.choice(_PRIORITIES))
            for t in task_names)))
    return Case(f"gen-{index:03d}", duration, tuple(participants))


def generated_replay_case(index: int) -> Case:
    rng = random.Random(f"{CORPUS_SEED}:replay:{index}")
    step = rng.randint(3, 100)
    steps = rng.randint(4, 12)
    duration = step * steps
    shared_slot = step * rng.randrange(1, steps)
    priority = rng.choice(_PRIORITIES)
    process, tasks, early, ranked = rng.sample(_NAMES, 4)

    def times() -> tuple[int, ...]:
        # Only Replay is due at 1 ns. Both bursts coincide with a Step.
        burst = [shared_slot] * rng.randint(2, 12)
        other = [rng.randrange(duration) for _ in range(4)]
        return tuple(sorted([0, 1, *burst, *other, duration - 1, duration]))

    return Case(f"mixed-replay-{index:03d}", duration, (
        ProcessParticipant(process, step, priority),
        native(tasks, ("tick", rng.randint(step, 2 * step), 0, priority)),
        ReplayParticipant(early, times()),
        ReplayParticipant(ranked, times(),
                          priority if index % 2 else rng.choice(_PRIORITIES)),
    ))


def corpus() -> list[Case]:
    return (list(FIXED_CASES)
            + [generated_case(i) for i in range(CORPUS_SIZE)]
            + [generated_replay_case(i) for i in range(MIXED_REPLAY_SIZE)])
