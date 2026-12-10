"""Read the GitHub Actions workflows as text, and the dev extra.

The suite has no YAML parser, by design: these helpers split the workflow
text on the fixed indentation that the workflows use.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"


def jobs(workflow: str) -> dict[str, str]:
    """The text of each job under `jobs:`, by job id."""
    body = workflow.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):[ \t]*(?:#.*)?\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def workflow_jobs(name: str) -> dict[str, str]:
    """The jobs of the workflow file `name`, for example "ci.yml"."""
    return jobs((WORKFLOWS_DIR / name).read_text())


def dev_extra() -> list[str]:
    """The requirements of the `dev` extra in python/pyproject.toml."""
    pyproject = tomllib.loads((ROOT / "python" / "pyproject.toml").read_text())
    return pyproject["project"]["optional-dependencies"]["dev"]
