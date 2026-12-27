"""`sil check` preserves runner verdicts and reports startup errors."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from toys import toy_manifest


def run_check_with_runner(
    runner: Path, manifest: Path, *arguments: str,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sil.cli", "check", str(manifest),
         "--runner", str(runner), *arguments],
        capture_output=True, text=True,
    )


def write_toy_manifest(tmp_path):
    return toy_manifest(duration_ns=10_000_000).write(tmp_path / "m.json").path


def assert_one_runner_error_line(proc, runner):
    assert proc.returncode == 2, proc.stderr
    assert "Traceback" not in proc.stderr
    lines = proc.stderr.strip().splitlines()
    assert len(lines) == 1, proc.stderr
    assert "sil check: error: cannot start runner" in lines[0]
    assert str(runner) in lines[0]


def test_a_missing_runner_exits_with_usage_status_and_one_line(tmp_path):
    runner = tmp_path / "no-such-sil-run"

    proc = run_check_with_runner(runner, write_toy_manifest(tmp_path))

    assert_one_runner_error_line(proc, runner)


def test_a_runner_that_is_not_executable_exits_with_usage_status(tmp_path):
    runner = tmp_path / "sil-run-not-executable"
    runner.write_text("#!/bin/sh\n")
    os.chmod(runner, 0o644)

    proc = run_check_with_runner(runner, write_toy_manifest(tmp_path))

    assert_one_runner_error_line(proc, runner)


def write_noisy_manifest(tmp_path: Path, *, fail: bool = False) -> Path:
    participant = tmp_path / "noisy.py"
    participant.write_text(
        "import sys\n"
        "from sil.participant import ParticipantFailure, StepParticipant, run\n"
        "class Noisy(StepParticipant):\n"
        "    def on_step(self, t, dt, inputs):\n"
        "        sys.stderr.buffer.write(b'before \\xff after\\n')\n"
        "        sys.stderr.buffer.flush()\n"
        "        if sys.argv[1:] == ['fail']:\n"
        "            raise ParticipantFailure('deliberate Step failure')\n"
        "run(Noisy())\n"
    )
    manifest = toy_manifest(duration_ns=10_000_000)
    command = [sys.executable, str(participant)]
    if fail:
        command.append("fail")
    manifest.add_process(
        "noisy", command=command, step_period_ns=10_000_000,
    )
    return manifest.write(tmp_path / "noisy.json").path


@pytest.mark.parametrize("arguments", [(), ("--json",)], ids=["text", "json"])
def test_non_utf8_stderr_keeps_a_successful_check_deterministic(
    sil_run: Path, tmp_path: Path, arguments: tuple[str, ...],
):
    kept = tmp_path / "kept"
    proc = run_check_with_runner(sil_run, write_noisy_manifest(tmp_path),
                                 "--keep", str(kept), *arguments)

    assert proc.returncode == 0, proc.stderr
    assert (kept / "run1.mcap").is_file()
    assert (kept / "run2.mcap").is_file()
    if arguments:
        assert json.loads(proc.stdout)["verdict"] == "deterministic"
    else:
        assert proc.stdout.startswith("deterministic: ")


def test_non_utf8_stderr_keeps_a_failed_runs_status_and_diagnostic(
    sil_run: Path, tmp_path: Path,
):
    manifest = write_noisy_manifest(tmp_path, fail=True)
    direct = subprocess.run(
        [str(sil_run), str(manifest), "-o", str(tmp_path / "direct.mcap")],
        capture_output=True,
    )
    assert direct.returncode == 1, direct.stderr
    assert b"before \xff after\n" in direct.stderr

    proc = run_check_with_runner(sil_run, manifest)

    assert proc.returncode == direct.returncode, proc.stderr
    assert "before " in proc.stderr
    assert " after\n" in proc.stderr
    assert "deliberate Step failure" in proc.stderr
    assert "Traceback" not in proc.stderr
