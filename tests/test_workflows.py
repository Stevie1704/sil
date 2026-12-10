"""Text checks over the GitHub Actions workflows (no YAML parser, by design)."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def jobs(workflow: str) -> dict[str, str]:
    """The text of each job under `jobs:`, by job id."""
    body = workflow.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def jobs_without_timeout(workflow: str) -> list[str]:
    return [name for name, job in jobs(workflow).items()
            if not re.search(r"^    timeout-minutes: \d+$", job, flags=re.MULTILINE)]


FIXTURE = """\
on: push
jobs:
  bounded:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: true
  unbounded:
    runs-on: ubuntu-24.04
    steps:
      - run: true
        timeout-minutes: 5
"""


def test_a_job_without_a_job_level_limit_is_found():
    assert jobs_without_timeout(FIXTURE) == ["unbounded"]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_workflow_job_has_a_time_limit(path: Path):
    workflow = path.read_text()
    assert jobs(workflow), f"{path.name} has no jobs"
    assert jobs_without_timeout(workflow) == []
