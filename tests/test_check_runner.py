"""`sil check` reports a runner that cannot start as a usage error, not a
traceback (issue #424)."""

import os
import subprocess
import sys

from toys import toy_manifest


def run_check_with_runner(runner, manifest):
    return subprocess.run(
        [sys.executable, "-m", "sil.check", str(manifest),
         "--runner", str(runner)],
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
