"""The machine-readable failure report of a failed Run (issue #272)."""

from __future__ import annotations

import json
import resource
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import ROOT
from sil.fmi.description import library_suffix
from test_replay_bounded import ticks_at, write_recording
from toys import add_slow_subscriber, toy_manifest


FAILURE_MODES = ROOT / "tests" / "participants" / "failure_modes.py"
TIMEOUT_PARTICIPANT = ROOT / "tests" / "participants" / "timeout.py"

# A 10 ms Step period, so the failing Step at 30 ms is Step index 3.
STEP_PERIOD_NS = 10_000_000
FAIL_AT_NS = 30_000_000


def failing_manifest(tmp_path: Path, mode: str) -> Path:
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_process(
        "controller",
        command=[sys.executable, str(FAILURE_MODES), mode, str(FAIL_AT_NS)],
        step_period_ns=STEP_PERIOD_NS,
    )
    return manifest.write(tmp_path / f"{mode}.json").path


def run(sil_run: Path, manifest: Path, *args: str):
    out = manifest.parent / "out.mcap"
    proc = subprocess.run(
        [str(sil_run), str(manifest), "-o", str(out), *args],
        capture_output=True,
        text=True,
        cwd=manifest.parent,
    )
    return proc, Path(str(out) + ".failure.json")


def test_nonzero_exit_is_reported_with_status_time_and_stderr(
    sil_run, tmp_path
):
    proc, report_path = run(sil_run, failing_manifest(tmp_path, "exit"))

    assert proc.returncode == 1, proc.stderr
    assert (
        "participant 'controller' exited unexpectedly with status 3 "
        "during Step 3 at virtual time 30000000 ns"
    ) in proc.stderr
    # The child's stderr is still passed through.
    assert "stderr line 29 at t=30000000" in proc.stderr

    report = json.loads(report_path.read_text())
    assert report["schema_version"] == 1
    assert report["exit_code"] == 1
    assert report["category"] == "exit"
    assert report["participant"] == "controller"
    assert report["exit_status"] == 3
    assert report["signal"] is None
    assert report["virtual_time_ns"] == FAIL_AT_NS
    assert report["step_index"] == 3
    assert report["stderr_tail"] == [
        f"stderr line {index} at t=30000000" for index in range(10, 30)
    ]


def test_signal_is_reported_with_signal_number_and_time(sil_run, tmp_path):
    proc, report_path = run(sil_run, failing_manifest(tmp_path, "signal"))

    assert proc.returncode == 1, proc.stderr
    assert (
        "participant 'controller' was terminated unexpectedly by signal 9 "
        "during Step 3 at virtual time 30000000 ns"
    ) in proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "exit"
    assert report["participant"] == "controller"
    assert report["exit_status"] is None
    assert report["signal"] == 9
    assert report["virtual_time_ns"] == FAIL_AT_NS
    assert report["step_index"] == 3


def test_signal_at_shutdown_is_reported_as_exit(sil_run, tmp_path):
    # FAIL_AT_NS lies past the end, so every Step succeeds.
    manifest = toy_manifest(duration_ns=FAIL_AT_NS)
    manifest.add_process(
        "controller",
        command=[
            sys.executable, str(FAILURE_MODES), "segv_at_shutdown",
            str(FAIL_AT_NS),
        ],
        step_period_ns=STEP_PERIOD_NS,
    )
    path = manifest.write(tmp_path / "segv.json").path

    proc, report_path = run(
        sil_run, path, "--participant-timeout-ms", "5000"
    )

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "exit"
    assert report["participant"] == "controller"
    assert report["signal"] == 11
    assert report["step_index"] == 2
    assert report["virtual_time_ns"] == 20_000_000


def test_protocol_violation_is_reported_as_protocol(sil_run, tmp_path):
    proc, report_path = run(sil_run, failing_manifest(tmp_path, "protocol"))

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "protocol"
    assert report["participant"] == "controller"
    assert report["virtual_time_ns"] == FAIL_AT_NS
    assert report["step_index"] == 3
    assert "expected step_done" in report["message"]


def test_extra_response_line_is_reported_with_its_step(sil_run, tmp_path):
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_process(
        "controller",
        command=[
            sys.executable,
            str(ROOT / "tests" / "participants" / "framing_fault.py"),
            "extra", str(FAIL_AT_NS), "0",
        ],
        step_period_ns=STEP_PERIOD_NS,
    )
    proc, report_path = run(
        sil_run, manifest.write(tmp_path / "extra.json").path
    )

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "protocol"
    assert report["participant"] == "controller"
    assert report["virtual_time_ns"] == FAIL_AT_NS
    assert report["step_index"] == 3
    assert report["message"] == (
        "participant 'controller': extra data after the step_done response "
        "of Step 3 at virtual time 30000000 ns"
    )


def publishing_manifest(tmp_path: Path, mode: str) -> Path:
    """A controller that publishes on `ticks` to a subscriber of capacity 1."""
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_channel("ticks", schema="toy.Counter")
    manifest.add_process(
        "controller",
        command=[
            sys.executable, str(FAILURE_MODES), mode, str(FAIL_AT_NS), "ticks"
        ],
        step_period_ns=STEP_PERIOD_NS,
        publishes=["ticks"],
    )
    add_slow_subscriber(manifest, capacity=1)
    return manifest.write(tmp_path / f"{mode}.json").path


def test_wrong_size_output_names_the_participant_and_step(sil_run, tmp_path):
    proc, report_path = run(sil_run, publishing_manifest(tmp_path, "wrong_size"))

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "run"
    assert report["participant"] == "controller"
    assert report["virtual_time_ns"] == FAIL_AT_NS
    assert report["step_index"] == 3
    assert report["message"] == (
        "participant 'controller' published 5 bytes on 'ticks' but schema "
        "'toy.Counter' is 16 bytes during Step 3 at virtual time 30000000 ns"
    )


def test_route_overflow_names_the_publisher_and_step(sil_run, tmp_path):
    proc, report_path = run(sil_run, publishing_manifest(tmp_path, "burst"))

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "run"
    assert report["participant"] == "controller"
    assert report["virtual_time_ns"] == FAIL_AT_NS
    assert report["step_index"] == 3
    assert "publisher 'controller'" in report["message"]
    assert "policy 'fail'" in report["message"]
    assert report["message"].endswith(
        " during Step 3 at virtual time 30000000 ns"
    )


def test_replay_route_overflow_names_the_replay_and_virtual_time(
    sil_run, tmp_path
):
    # Two recorded Messages at the same instant overflow a route of capacity 1.
    recording = write_recording(
        tmp_path / "ticks.mcap", ticks_at(FAIL_AT_NS, FAIL_AT_NS)
    )
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_channel("ticks", schema="toy.Counter")
    manifest.add_replay("rep", recording=str(recording), channels=["ticks"])
    add_slow_subscriber(manifest, capacity=1)
    path = manifest.write(tmp_path / "replay.json").path

    proc, report_path = run(sil_run, path)

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "run"
    assert report["participant"] == "rep"
    assert report["virtual_time_ns"] == FAIL_AT_NS
    assert report["step_index"] is None
    assert report["message"].startswith(
        "participant 'rep': subscriber route capacity exceeded: ")
    assert "publisher 'rep'" in report["message"]
    assert "policy 'fail'" in report["message"]
    assert report["message"].endswith(" at virtual time 30000000 ns")
    assert report["message"] in proc.stderr


@pytest.mark.parametrize(
    "mode",
    ["ready_number", "ready_array", "ready_op", "ready_reason", "ready_failure"],
)
def test_malformed_ready_is_a_protocol_failure_of_the_participant(
    sil_run, tmp_path, mode
):
    proc, report_path = run(sil_run, failing_manifest(tmp_path, mode))

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "protocol"
    assert report["participant"] == "controller"
    assert report["virtual_time_ns"] is None
    assert report["step_index"] is None
    assert report["message"].startswith(
        "participant 'controller': malformed ready during initialization: "
    )
    assert report["message"] in proc.stderr


def test_response_deadline_is_reported_as_timeout(sil_run, tmp_path):
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_process(
        "hung",
        command=[
            sys.executable,
            str(ROOT / "tests" / "participants" / "timeout.py"),
            "step",
        ],
        step_period_ns=STEP_PERIOD_NS,
    )
    path = manifest.write(tmp_path / "timeout.json").path

    proc, report_path = run(
        sil_run, path, "--participant-timeout-ms", "200"
    )

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "timeout"
    assert report["participant"] == "hung"
    # The first Step, at virtual time 0, never gets an answer.
    assert report["virtual_time_ns"] == 0
    assert report["step_index"] == 0
    assert report["message"] == (
        "participant 'hung': timeout waiting for step_done response during "
        "Step at virtual time 0 ns"
    )


def test_manifest_error_is_reported_with_exit_code_2(sil_run, tmp_path):
    manifest = tmp_path / "broken.json"
    manifest.write_text("{")

    proc, report_path = run(sil_run, manifest)

    assert proc.returncode == 2, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["exit_code"] == 2
    assert report["category"] == "manifest"
    assert report["participant"] is None
    assert report["virtual_time_ns"] is None


def test_successful_run_writes_no_report_and_removes_a_stale_one(
    sil_run, tmp_path
):
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_process(
        "controller",
        # Fails only after the Run has ended, so every Step succeeds.
        command=[sys.executable, str(FAILURE_MODES), "exit", "1000000000"],
        step_period_ns=STEP_PERIOD_NS,
    )
    path = manifest.write(tmp_path / "ok.json").path
    stale = tmp_path / "out.mcap.failure.json"
    stale.write_text("{}")

    proc, report_path = run(sil_run, path)

    assert proc.returncode == 0, proc.stderr
    assert report_path == stale
    assert not report_path.exists()


def test_pipe_failure_is_a_spawn_failure_with_the_errno_text(
    sil_run, tmp_path
):
    # #430: a descriptor limit that the runner reaches at the participant's
    # pipes. The runner opens a different number of descriptors before the
    # spawn on each platform, so the test raises the limit until the first
    # Run gets that far.
    path = failing_manifest(tmp_path, "exit")

    def limit_descriptors(limit):
        return lambda: resource.setrlimit(
            resource.RLIMIT_NOFILE,
            (limit, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))

    for limit in range(4, 128):
        report_path = Path(str(tmp_path / "out.mcap") + ".failure.json")
        report_path.unlink(missing_ok=True)
        proc = subprocess.run(
            [str(sil_run), str(path), "-o", str(tmp_path / "out.mcap")],
            capture_output=True, text=True, cwd=tmp_path,
            preexec_fn=limit_descriptors(limit))
        if not report_path.exists():
            continue
        report = json.loads(report_path.read_text())
        if report["category"] == "spawn":
            break
    else:
        pytest.fail("no descriptor limit stopped the Run at the spawn")

    assert proc.returncode == 1, proc.stderr
    assert report["participant"] == "controller"
    assert report["message"] == (
        "participant 'controller': pipe failed: Too many open files")
    assert report["message"] in proc.stderr


def test_native_library_without_init_is_a_manifest_error(
    sil_run, build_dir, tmp_path
):
    # #430: the runner closes the library before it reports the error. The
    # FMU fixture is a shared library that exports no sil_participant_init.
    library = build_dir / f"ArrayEcho{library_suffix()}"
    manifest = toy_manifest(duration_ns=STEP_PERIOD_NS)
    manifest.add_native("controller", library=str(library))
    path = manifest.write(tmp_path / "no_init.json").path

    proc, report_path = run(sil_run, path)

    assert proc.returncode == 2, proc.stderr
    assert (
        "participant 'controller': library exports no sil_participant_init"
    ) in proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "manifest"


def test_stdout_read_failure_names_the_step_and_the_errno_text(
    sil_run, build_dir, tmp_path
):
    # #432: a failed read of the child's stdout is not a child exit. The
    # native fixture replaces the runner's read end at 5 ms, so the read for
    # the Step at 10 ms fails with EBADF while the child still runs.
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_process(
        "controller",
        # Fails only after the Run has ended, so the child answers every Step.
        command=[sys.executable, str(FAILURE_MODES), "exit", "1000000000"],
        step_period_ns=STEP_PERIOD_NS,
    )
    manifest.add_native(
        "breaker", library=str(build_dir / "stdout_breaker.silp"))
    path = manifest.write(tmp_path / "read.json").path

    proc, report_path = run(sil_run, path)

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["message"] == (
        "participant 'controller': read stdout failed during Step 1 at "
        "virtual time 10000000 ns: Bad file descriptor")
    assert report["category"] == "run"
    assert report["participant"] == "controller"
    assert report["step_index"] == 1
    assert report["virtual_time_ns"] == STEP_PERIOD_NS
    assert "exited unexpectedly" not in proc.stderr


def test_stdout_read_failure_during_shutdown_names_the_errno_text(
    sil_run, build_dir, tmp_path
):
    # The one Step of the Process participant is at 0 ns; the fixture breaks
    # the read end at 5 ms. The child takes 3 s to exit after `shutdown`, so
    # the shutdown wait reads the broken end before the child exits.
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_process(
        "controller",
        command=[sys.executable, str(TIMEOUT_PARTICIPANT), "slow-exit"],
        step_period_ns=100_000_000,
    )
    manifest.add_native(
        "breaker", library=str(build_dir / "stdout_breaker.silp"))
    path = manifest.write(tmp_path / "shutdown_read.json").path

    proc, report_path = run(sil_run, path)

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["message"] == (
        "participant 'controller': read stdout failed during shutdown after "
        "Step 0 at virtual time 0 ns: Bad file descriptor")
    assert report["category"] == "run"
    assert report["participant"] == "controller"


def test_exec_failure_is_a_spawn_failure_with_the_errno_text(
    sil_run, tmp_path
):
    # The file is executable, so the Manifest accepts it, but exec cannot
    # find its interpreter. The child reports the errno, and the runner
    # names it.
    program = tmp_path / "missing_interpreter"
    program.write_text("#!/nonexistent/interpreter\n")
    program.chmod(0o755)
    manifest = toy_manifest(duration_ns=100_000_000)
    manifest.add_process("controller", command=[str(program)],
                         step_period_ns=STEP_PERIOD_NS)
    proc, report_path = run(
        sil_run, manifest.write(tmp_path / "m.json").path)

    assert proc.returncode == 1, proc.stderr
    report = json.loads(report_path.read_text())
    assert report["category"] == "spawn"
    assert report["participant"] == "controller"
    assert report["step_index"] is None
    assert report["message"] == (
        "participant 'controller': exec failed: No such file or directory")
