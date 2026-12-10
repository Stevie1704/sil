"""The ruff lint gate: CI and `make lint` check with the ruff that the dev extra pins."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from workflow_text import ROOT, dev_extra, workflow_jobs


def dev_ruff_pin() -> str:
    pins = [req for req in dev_extra() if re.fullmatch(r"ruff==[0-9.]+", req)]
    assert pins, "the dev extra must pin ruff exactly"
    return pins[0]


def test_ci_lint_job_runs_make_lint_with_the_dev_ruff_pin():
    job = workflow_jobs("ci.yml")["lint"]
    # Only ruff, at the version that local `make venv` installs.
    assert f'"{dev_ruff_pin()}"' in job
    assert "make lint" in job
    assert "cmake" not in job
    # Without the stamp, `make lint` installs the whole dev extra first.
    assert "touch .venv/.dev-installed" in job


def test_make_lint_checks_the_source_tools_and_tests():
    makefile = (ROOT / "Makefile").read_text()
    assert re.search(r"^lint: .*\n\t\$\(PYTHON\) -m ruff check python/src tools tests$",
                     makefile, flags=re.MULTILINE)


def venv_plan(tmp_path: Path, *newer: str) -> str:
    """What `make -n venv` would run on an existing .venv once `newer` change."""
    tmp_path.mkdir(exist_ok=True)
    shutil.copy(ROOT / "Makefile", tmp_path / "Makefile")
    (tmp_path / "python").mkdir()
    inputs = ("python/pyproject.toml", "python/requirements-dev.lock")
    for name in inputs:
        (tmp_path / name).write_text("")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    installed = (tmp_path / ".venv" / "bin" / "python", tmp_path / ".venv" / ".dev-installed")
    for path in installed:
        path.write_text("")
    for path in (*(tmp_path / name for name in inputs), *installed):
        os.utime(path, (1_000_000, 1_000_000))
    for name in newer:
        os.utime(tmp_path / name, (2_000_000, 2_000_000))
    result = subprocess.run(["make", "-n", "venv"], cwd=tmp_path, check=True,
                            capture_output=True, text=True)
    return result.stdout


def test_make_venv_keeps_an_up_to_date_venv(tmp_path: Path):
    assert "uv pip install" not in venv_plan(tmp_path)


def test_make_venv_reinstalls_when_the_dev_requirements_change(tmp_path: Path):
    # A .venv from before ruff joined the dev extra must get it on `make lint`.
    for changed in ("python/pyproject.toml", "python/requirements-dev.lock"):
        plan = venv_plan(tmp_path / changed.replace("/", "-"), changed)
        assert "uv venv" not in plan, changed
        assert "uv pip install" in plan, changed
