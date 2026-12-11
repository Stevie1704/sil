"""Issue #448: each first-Run path of `docs/first-run.md`, run as printed.

The test reads the command blocks after the `<!-- first-run:PATH -->` and
`<!-- first-run:PATH-seal -->` markers and runs them one after the other in
an empty directory, with only the staged installation (the wheel's venv and
the CMake install prefix) on `PATH`.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import ROOT
from test_staged_install import installed_environment

PAGE = ROOT / "docs" / "first-run.md"
MARKED_BLOCK = re.compile(r"<!-- first-run:([a-z-]+) -->\n```sh\n(.*?)```", re.S)
PATHS = ["native", "process", "fmu"]


def marked_blocks() -> dict[str, str]:
    return dict(MARKED_BLOCK.findall(PAGE.read_text()))


def fmu_binary_skip_reason() -> str | None:
    """Why this host can build no FMU binary that the importer loads."""
    from sil.fmi import platform_directory

    try:
        platform_directory()
    except KeyError:
        return "the FMI importer has no binaries/ directory for this host"
    return None


def test_the_page_marks_a_check_and_a_seal_block_for_each_path():
    blocks = marked_blocks()

    assert sorted(blocks) == sorted([*PATHS, *(f"{p}-seal" for p in PATHS)])
    for path in PATHS:
        lines = [line for line in blocks[path].splitlines() if line.strip()]
        assert len(lines) <= 8, path
        assert lines[-1].startswith("sil check "), path
        seal = blocks[f"{path}-seal"].splitlines()
        assert seal[-2:] == ["sil bundle seal bundle",
                             "sil bundle run bundle -o evidence"], path


@pytest.mark.parametrize("path", PATHS)
def test_a_first_run_path_ends_with_a_check_and_a_sealed_bundle(
    installed_python: Path, staged_prefix: Path, tmp_path: Path, path: str,
):
    if path == "fmu" and (reason := fmu_binary_skip_reason()):
        pytest.skip(reason)
    env = installed_environment(installed_python)
    env["PATH"] = str(staged_prefix / "bin") + os.pathsep + env["PATH"]

    blocks = marked_blocks()
    script = blocks[path] + blocks[f"{path}-seal"]

    proc = subprocess.run(["sh", "-e", "-x", "-c", script],
                          cwd=tmp_path, env=env, capture_output=True,
                          text=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    assert any(line.startswith("deterministic: ") for line in lines), proc.stdout
    assert any(line.startswith("lock sha256 ") for line in lines), proc.stdout
    assert any(line.startswith("bundle ") and line.endswith(": pass")
               for line in lines), proc.stdout
    assert (tmp_path / "evidence" / "summary.json").is_file()
