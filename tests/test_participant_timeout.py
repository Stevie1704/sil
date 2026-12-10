"""Run-boundary tests for process-participant response deadlines (issue #114)."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import ROOT
from test_run_boundary import read_mcap
from toys import toy_manifest

from sil.manifest import Manifest


TIMEOUT_PARTICIPANT = ROOT / "tests" / "participants" / "timeout.py"


def stalling_manifest(
    mode: str, observer: Path | None = None, *, duration_ns: int = 10
) -> Manifest:
    """One Process participant that answers or stalls as `mode` says."""
    manifest = toy_manifest(duration_ns=duration_ns)
    command = [sys.executable, str(TIMEOUT_PARTICIPANT), mode]
    if observer is not None:
        command.append(str(observer))
    manifest.add_process("hung", command=command, step_period_ns=1)
    return manifest


def timeout_manifest(
    tmp_path: Path,
    mode: str,
    observer: Path | None = None,
    *,
    duration_ns: int = 10,
):
    manifest = stalling_manifest(mode, observer, duration_ns=duration_ns)
    return manifest.write(tmp_path / f"{mode}.json").path


def _run(sil_run: Path, manifest: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(sil_run), str(manifest), *args],
        capture_output=True,
        text=True,
        # With --no-recording the runner still writes a provenance side-car
        # beside its default output path. Run beside the manifest so it
        # cannot land in whatever directory pytest was started from.
        cwd=manifest.parent,
    )


def test_timeout_argument_is_not_part_of_manifest_or_recording(
    sil_run, tmp_path
):
    manifest = timeout_manifest(tmp_path, "ok")
    without = _run(sil_run, manifest, "-o", str(tmp_path / "without.mcap"))
    with_deadline = _run(
        sil_run,
        manifest,
        "--participant-timeout-ms",
        str(2**63 - 1),
        "-o",
        str(tmp_path / "with.mcap"),
    )

    assert without.returncode == with_deadline.returncode == 0
    assert without.stdout == with_deadline.stdout
    assert (tmp_path / "without.mcap").read_bytes() == (
        tmp_path / "with.mcap"
    ).read_bytes()


@pytest.mark.parametrize(
    "arguments",
    [
        ["--participant-timeout-ms"],
        ["--participant-timeout-ms", "0"],
        ["--participant-timeout-ms", "-1"],
        ["--participant-timeout-ms", "1.5"],
        ["--participant-timeout-ms", "1", "--participant-timeout-ms", "2"],
        ["--participant-timeout-ms", str(2**63)],
    ],
)
def test_invalid_timeout_is_rejected_before_spawn(
    sil_run, tmp_path, arguments
):
    marker = tmp_path / "spawned"
    manifest = timeout_manifest(tmp_path, "ok", marker)
    proc = _run(sil_run, manifest, *arguments, "--no-recording")

    assert proc.returncode == 2
    assert not marker.exists()


def test_timeout_during_initialization_is_a_run_failure(
    sil_run, tmp_path
):
    proc = _run(
        sil_run,
        timeout_manifest(tmp_path, "init"),
        "--participant-timeout-ms",
        "100",
        "--no-recording",
    )

    assert proc.returncode == 1
    assert "hung" in proc.stderr
    assert "initialization" in proc.stderr
    assert "timeout" in proc.stderr


def test_timeout_during_step_reports_virtual_time(sil_run, tmp_path):
    proc = _run(
        sil_run,
        timeout_manifest(tmp_path, "step"),
        "--participant-timeout-ms",
        "100",
        "--no-recording",
    )

    assert proc.returncode == 1
    assert "hung" in proc.stderr
    assert "step" in proc.stderr
    assert "virtual time 0 ns" in proc.stderr


def test_each_step_gets_a_fresh_deadline(sil_run, tmp_path):
    # Each Step sleeps 200 ms, so three Steps need 600 ms in sum. Each Step
    # fits its own 500 ms deadline, with margin for a slow CI host.
    proc = _run(
        sil_run,
        timeout_manifest(tmp_path, "slow", duration_ns=3),
        "--participant-timeout-ms",
        "500",
        "--no-recording",
    )

    assert proc.returncode == 0, proc.stderr


def test_partial_response_does_not_extend_step_deadline(sil_run, tmp_path):
    proc = _run(
        sil_run,
        timeout_manifest(tmp_path, "partial"),
        "--participant-timeout-ms",
        "100",
        "--no-recording",
    )

    assert proc.returncode == 1
    assert "timeout" in proc.stderr
    assert "virtual time 0 ns" in proc.stderr


def test_timeout_reaps_sigterm_ignoring_child_and_removes_working_directory(
    sil_run, tmp_path
):
    observer = tmp_path / "observer.txt"
    proc = _run(
        sil_run,
        timeout_manifest(tmp_path, "ignore-term", observer),
        "--participant-timeout-ms",
        "100",
        "--no-recording",
    )

    assert proc.returncode == 1
    pid_text, working_directory = observer.read_text().splitlines()
    pid = int(pid_text)
    assert not Path(working_directory).exists()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_timeout_leaves_only_a_partial_recording_on_failure(sil_run, tmp_path):
    output = tmp_path / "partial.mcap"
    manifest = timeout_manifest(tmp_path, "step")
    proc = _run(
        sil_run,
        manifest,
        "--participant-timeout-ms",
        "100",
        "-o",
        str(output),
    )

    assert proc.returncode == 1
    assert output.exists()
    metadata, messages = read_mcap(output)
    assert metadata["manifest_hash"] == hashlib.sha256(
        manifest.read_bytes()
    ).hexdigest()
    assert messages == []


# The shutdown wait (issue #428). A Step period of 1 ns and a duration of
# 10 ns make the last Step index 9, at virtual time 9 ns.


@pytest.mark.parametrize(
    "arguments", [[], ["--participant-timeout-ms", "5000"]]
)
def test_slow_exit_after_shutdown_passes(sil_run, tmp_path, arguments):
    proc = _run(
        sil_run,
        timeout_manifest(tmp_path, "slow-exit"),
        *arguments,
        "--no-recording",
    )

    assert proc.returncode == 0, proc.stderr


def test_stdout_after_shutdown_is_discarded(sil_run, tmp_path):
    proc = _run(
        sil_run, timeout_manifest(tmp_path, "chatty-exit"), "--no-recording"
    )

    assert proc.returncode == 0, proc.stderr


def test_no_exit_after_shutdown_is_a_timeout(sil_run, tmp_path):
    output = tmp_path / "out.mcap"
    proc = _run(
        sil_run,
        timeout_manifest(tmp_path, "ignore-shutdown"),
        "--participant-timeout-ms",
        "500",
        "-o",
        str(output),
    )

    assert proc.returncode == 1
    report = json.loads(Path(f"{output}.failure.json").read_text())
    assert report["category"] == "timeout"
    assert report["participant"] == "hung"
    assert report["step_index"] == 9
    assert report["virtual_time_ns"] == 9
    assert report["signal"] == signal.SIGKILL
    assert report["message"] == (
        "participant 'hung' did not exit within 500 ms after shutdown "
        "after Step 9 at virtual time 9 ns"
    )


def _wait_for_file(path: Path, timeout_s: float = 10) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.01)
    raise AssertionError(f"{path} did not appear")


def test_output_after_shutdown_does_not_stop_the_deadline(sil_run, tmp_path):
    # The child writes to stdout after `shutdown`, keeps stdout open and does
    # not exit. A runner that reads stdout until the pipe is empty blocks in
    # the next read and never sees the deadline.
    observer = tmp_path / "observer"
    output = tmp_path / "out.mcap"
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [
                str(sil_run),
                str(timeout_manifest(tmp_path, "chatty-hang", observer)),
                "--participant-timeout-ms",
                "300",
                "-o",
                str(output),
            ],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            timeout=20,
        )
    finally:
        _kill_observed(observer)
    elapsed = time.monotonic() - started

    assert proc.returncode == 1, proc.stderr
    report = json.loads(Path(f"{output}.failure.json").read_text())
    assert report["category"] == "timeout"
    assert report["message"] == (
        "participant 'hung' did not exit within 300 ms after shutdown "
        "after Step 9 at virtual time 9 ns"
    )
    # Start-up, the Steps and the escalation take less than this.
    assert elapsed < 10


def test_sigterm_during_shutdown_output_is_interrupted(sil_run, tmp_path):
    observer = tmp_path / "observer"
    output = tmp_path / "out.mcap"
    runner = subprocess.Popen(
        [
            str(sil_run),
            str(timeout_manifest(tmp_path, "chatty-hang", observer)),
            "-o",
            str(output),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=tmp_path,
    )
    try:
        _wait_for_file(Path(f"{observer}.shutdown"))
        # Give the runner time to read the late output.
        time.sleep(0.2)
        runner.send_signal(signal.SIGTERM)
        _, stderr = runner.communicate(timeout=10)
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait()
            _kill_observed(observer)

    assert runner.returncode == 1, stderr
    report = json.loads(Path(f"{output}.failure.json").read_text())
    assert report["category"] == "interrupted"


def _kill_observed(observer: Path) -> None:
    """Ends a fixture child that a hung runner left behind."""
    try:
        pid = int(observer.read_text().split()[0])
        os.killpg(pid, signal.SIGKILL)
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        pass
