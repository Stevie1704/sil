"""The adopter CI example (issue #446): the page, the job and the JUnit check."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

from conftest import ROOT
from workflow_text import workflow_jobs

from sil.matrix import write_junit

EXAMPLE = ROOT / "examples" / "ci" / "github-actions.yml"
PAGE = ROOT / "docs" / "ci.md"
CHECK = ROOT / "tools" / "check_matrix_junit.py"


def yaml_blocks(markdown: str) -> list[str]:
    return re.findall(r"^```yaml\n(.*?)^```$", markdown, flags=re.MULTILINE | re.DOTALL)


def test_the_page_shows_the_example_job_unchanged():
    assert yaml_blocks(PAGE.read_text()) == [EXAMPLE.read_text()]


def _junit(tmp_path: Path, statuses: dict[str, str] | list[tuple[str, str]]) -> Path:
    """The junit.xml that `sil bundle matrix` writes for these case statuses."""
    cases = statuses.items() if isinstance(statuses, dict) else statuses
    results = [{"name": name, "status": status, "reason": "" if status == "pass" else "x",
                "required": status == "pass", "observations": {"duration_s": 1.0},
                "evidence": None, "log": None}
               for name, status in cases]
    write_junit(tmp_path, results)
    return tmp_path / "junit.xml"


def _check(junit: Path, *expected: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), str(junit), *expected],
                          capture_output=True, text=True)


def test_the_junit_check_accepts_the_expected_results(tmp_path: Path):
    junit = _junit(tmp_path, {"library": "pass", "fmu-replay": "pass",
                              "wrong-lock": "manifest-error"})
    proc = _check(junit, "library=pass", "fmu-replay=pass", "wrong-lock=error")
    assert proc.returncode == 0, proc.stderr


def test_the_junit_check_names_each_unexpected_result(tmp_path: Path):
    junit = _junit(tmp_path, {"library": "behavioral-failure", "wrong-lock": "pass"})
    proc = _check(junit, "library=pass", "fmu-replay=pass", "wrong-lock=error")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == [
        "library: expected pass, got failure",
        "fmu-replay: expected pass, got no testcase",
        "wrong-lock: expected error, got pass",
    ]


def test_the_junit_check_refuses_an_unexpected_case(tmp_path: Path):
    junit = _junit(tmp_path, {"library": "pass", "extra": "timeout"})
    proc = _check(junit, "library=pass")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["extra: expected no testcase, got error"]


def test_the_junit_check_refuses_a_repeated_case_that_hides_a_failure(tmp_path: Path):
    junit = _junit(tmp_path, [("library", "behavioral-failure"), ("library", "pass")])
    proc = _check(junit, "library=pass")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["library: more than one testcase"]


def test_the_junit_check_refuses_a_missing_or_malformed_file(tmp_path: Path):
    malformed = tmp_path / "junit.xml"
    malformed.write_text("<testsuite><testcase", encoding="utf-8")
    for junit in (tmp_path / "absent.xml", malformed):
        proc = _check(junit, "library=pass")
        assert proc.returncode == 2
        assert proc.stderr.startswith(f"cannot read {junit}: ")
        assert "Traceback" not in proc.stderr


def test_the_example_job_pins_the_image_by_digest_and_keeps_results_on_failure():
    job = EXAMPLE.read_text()
    assert re.search(r"SIL_IMAGE: ghcr\.io/stevie1704/sil@sha256:[0-9a-f]{64}\n", job)
    uploads = re.findall(r"if: always\(\)\n\s+uses: actions/upload-artifact@[0-9a-f]{40} ", job)
    assert len(uploads) == 1
    for kept in ("matrix/junit.xml", "matrix/summary.json", "matrix/logs/"):
        assert kept in job


def test_the_repository_workflow_runs_the_published_script():
    workflow = (ROOT / ".github" / "workflows" / "adopter-ci-example.yml").read_text()
    assert "examples/ci/sil-ci.sh prepare " in workflow
    assert "examples/ci/sil-ci.sh matrix " in workflow
    assert "- 'examples/ci/**'" in workflow


def test_the_repository_workflow_runs_when_an_example_that_the_script_builds_changes():
    workflow = (ROOT / ".github" / "workflows" / "adopter-ci-example.yml").read_text()
    for path in ("examples/library/**", "examples/fmu-replay/**"):
        assert f"- '{path}'" in workflow


def test_the_repository_workflow_runs_the_published_job_with_its_pinned_image():
    published = workflow_jobs("adopter-ci-example.yml")["published"]
    # The example file is the one source of the digest.
    assert not re.search(r"[0-9a-f]{64}", published)
    assert "examples/ci/github-actions.yml" in published
    assert 'docker pull "$SIL_IMAGE"' in published
    assert 'examples/ci/sil-ci.sh prepare "$SIL_IMAGE"' in published
    assert 'examples/ci/sil-ci.sh matrix "$SIL_IMAGE"' in published
    assert "library=pass fmu-replay=pass\n" in published


def _tool_dir(tmp_path: Path, nproc: str | None) -> Path:
    """A PATH with a recording `docker`, the tools sil-ci.sh needs, and maybe `nproc`."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("basename", "dirname", "mkdir", "id", "getconf"):
        (tools / name).symlink_to(shutil.which(name))
    (tools / "docker").write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/docker-args\n')
    (tools / "docker").chmod(0o755)
    if nproc is not None:
        (tools / "nproc").write_text(f"#!/bin/sh\necho {nproc}\n")
        (tools / "nproc").chmod(0o755)
    return tools


def _matrix_jobs(tmp_path: Path, tools: Path) -> str:
    cases = tmp_path / "bundles" / "cases.json"
    cases.parent.mkdir()
    cases.write_text("{}")
    subprocess.run(["/bin/bash", str(ROOT / "examples" / "ci" / "sil-ci.sh"), "matrix",
                    "image", str(cases), str(tmp_path / "out")],
                   env={"PATH": str(tools)}, check=True)
    args = (tmp_path / "docker-args").read_text().split()
    return args[args.index("--jobs") + 1]


def test_the_matrix_runs_one_job_for_each_cpu_that_the_job_may_use(tmp_path: Path):
    assert _matrix_jobs(tmp_path, _tool_dir(tmp_path, nproc="3")) == "3"


def test_the_matrix_counts_online_cpus_where_there_is_no_nproc(tmp_path: Path):
    online = subprocess.run(["getconf", "_NPROCESSORS_ONLN"], capture_output=True,
                            text=True, check=True).stdout.strip()
    assert _matrix_jobs(tmp_path, _tool_dir(tmp_path, nproc=None)) == online
