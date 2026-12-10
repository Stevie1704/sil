"""A Process participant gets stdin, stdout and stderr from the runner, and no
other descriptor (#388).

The runner holds the Recording, the pipes of each participant that started
earlier, the mapped-region files and the diagnostics outputs while it starts a
participant. If one of them stays open across exec, a participant can write
into the Recording or into the protocol of another participant, and a child
that exits on stdin EOF stays alive while a sibling holds its stdin.
"""

import json
import os
import subprocess
import sys

import pytest

from sil.manifest import Manifest, SubscriberRoute

from conftest import COMPAT_ROUTE_CAPACITY, ROOT
from test_run_boundary import ARRAY_SCHEMAS


def participant(script, *args):
    return [sys.executable, str(ROOT / "tests" / "participants" / script),
            *args]


def manifest(path, report, *probe_args):
    """Two Process participants. The second is a shimmed probe that reads an
    shm Channel, so the runner holds a pipe set, arenas and a clock region
    when it starts the probe. The runner starts participants in name order,
    so the names set which one starts second."""
    m = Manifest(duration_ns=30_000_000)
    m.add_schemas(ARRAY_SCHEMAS)
    m.add_channel("payload", schema="big.Payload", transport="shm")
    m.add_process(
        "a_source",
        command=participant("array_source.py"),
        step_period_ns=10_000_000,
        publishes=["payload"],
    )
    m.add_process(
        "b_probe",
        command=participant("descriptor_probe.py", str(report), *probe_args),
        step_period_ns=10_000_000,
        subscribes=[SubscriberRoute("payload", capacity=COMPAT_ROUTE_CAPACITY)],
        shim=True,
    )
    return m.write(path).path


def test_the_second_participant_gets_no_runner_descriptor(run_sil, tmp_path):
    report = tmp_path / "descriptors.json"
    proc = run_sil(manifest(tmp_path / "m.json", report))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(report.read_text()) == {}


def environment_entries():
    return b"".join(f"{key}={value}".encode() + b"\0"
                    for key, value in os.environ.items())


def test_a_participant_of_a_diagnostics_run_gets_no_runner_descriptor(
        sil_diagnostics_launcher, sil_run_diagnostics, tmp_path):
    # The launcher path that `sil profile` uses, with the diagnostics outputs
    # open in the runner while it starts the participants.
    report = tmp_path / "descriptors.json"
    environment = tmp_path / "environment"
    environment.write_bytes(environment_entries())
    status_read, status_write = os.pipe()
    with environment.open("rb") as stream:
        proc = subprocess.run(
            [str(sil_diagnostics_launcher),
             "--status-fd", str(status_write),
             "--environment-fd", str(stream.fileno()),
             str(sil_run_diagnostics), str(manifest(tmp_path / "m.json", report)),
             "-o", str(tmp_path / "run.mcap"),
             "--diagnostics-out", str(tmp_path / "run.json"),
             "--activation-observations", str(tmp_path / "activations.jsonl")],
            capture_output=True, text=True, cwd=tmp_path,
            pass_fds=(status_write, stream.fileno()))
    os.close(status_write)
    with os.fdopen(status_read, "rb") as status:
        assert status.read() == b""
    assert proc.returncode == 0, proc.stderr
    assert json.loads(report.read_text()) == {}


def test_a_descriptor_the_runner_inherits_does_not_reach_a_participant(
        sil_run, tmp_path):
    # #431: a supervisor can start the runner with an extra open descriptor,
    # as `sil profile --collector scopes` does with events.bin.
    report = tmp_path / "descriptors.json"
    inherited = os.open(tmp_path / "inherited.bin",
                        os.O_RDWR | os.O_CREAT, 0o600)
    try:
        proc = subprocess.run(
            [str(sil_run), str(manifest(tmp_path / "m.json", report)),
             "-o", str(tmp_path / "run.mcap")],
            capture_output=True, text=True, cwd=tmp_path,
            pass_fds=(inherited,))
    finally:
        os.close(inherited)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(report.read_text()) == {}


def close_stdio():
    for fd in (0, 1, 2):
        os.close(fd)


def test_a_runner_without_stdio_gives_the_participant_working_stdio(
        sil_run, tmp_path):
    # #430: with 0, 1 and 2 closed, the participant must still get its pipes
    # as stdin, stdout and stderr, and nothing else.
    report = tmp_path / "descriptors.json"
    stdio = tmp_path / "stdio.json"
    proc = subprocess.run(
        [str(sil_run), str(manifest(tmp_path / "m.json", report, str(stdio))),
         "-o", str(tmp_path / "run.mcap")],
        cwd=tmp_path, preexec_fn=close_stdio)
    assert proc.returncode == 0
    assert json.loads(report.read_text()) == {}
    assert json.loads(stdio.read_text()) == {
        "0": "fifo", "1": "fifo", "2": "fifo"}


def run_without(sil_run, manifest_path, out, closed):
    def close_descriptors():
        for fd in closed:
            os.close(fd)
    return subprocess.run(
        [str(sil_run), str(manifest_path), "-o", str(out)],
        cwd=out.parent, preexec_fn=close_descriptors,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.mark.parametrize("closed", [(2,), (1, 2), (0, 1, 2)])
def test_a_runner_with_closed_stdio_writes_its_output_nowhere_else(
        sil_run, tmp_path, closed):
    # The probe writes a line to its stderr, and the runner forwards it to its
    # own stderr. With a closed standard descriptor, the Recording or a pipe
    # can take that number, and the forwarded line goes there.
    report = tmp_path / "descriptors.json"
    stdio = tmp_path / "stdio.json"
    path = manifest(tmp_path / "m.json", report, str(stdio))
    (tmp_path / "normal").mkdir()
    (tmp_path / "closed").mkdir()
    normal = run_without(sil_run, path, tmp_path / "normal" / "run.mcap", ())
    assert normal.returncode == 0
    proc = run_without(sil_run, path, tmp_path / "closed" / "run.mcap", closed)
    assert proc.returncode == 0
    assert ((tmp_path / "closed" / "run.mcap").read_bytes()
            == (tmp_path / "normal" / "run.mcap").read_bytes())
