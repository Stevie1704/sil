"""The ruff lint gate: CI and `make lint` check with the ruff that the dev extra pins."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def ci_jobs() -> dict[str, str]:
    """The text of each job in the ci workflow, by job id."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z0-9-]+):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def dev_ruff_pin() -> str:
    pyproject = (ROOT / "python" / "pyproject.toml").read_text()
    match = re.search(r'"(ruff==[0-9.]+)"', pyproject)
    assert match, "the dev extra must pin ruff exactly"
    return match.group(1)


def test_ci_lint_job_runs_make_lint_with_the_dev_ruff_pin():
    job = ci_jobs()["lint"]
    assert "runs-on: ubuntu-24.04\n" in job
    assert "timeout-minutes: 5\n" in job
    # Only ruff, at the version that local `make venv` installs.
    assert f'"{dev_ruff_pin()}"' in job
    assert "make lint" in job
    assert "cmake" not in job


def test_make_lint_checks_the_source_tools_and_tests():
    makefile = (ROOT / "Makefile").read_text()
    assert re.search(r"^lint: .*\n\t\$\(PYTHON\) -m ruff check python/src tools tests$",
                     makefile, flags=re.MULTILINE)
