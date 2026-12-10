"""Text checks over the GitHub Actions workflows (no YAML parser, by design)."""

import re
from pathlib import Path

import pytest
from workflow_text import ROOT, WORKFLOWS_DIR, dev_extra, jobs, workflow_jobs



def workflow_files(directory: Path) -> list[Path]:
    return sorted([*directory.glob("*.yml"), *directory.glob("*.yaml")])


WORKFLOWS = workflow_files(WORKFLOWS_DIR)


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


def test_a_job_id_with_a_trailing_comment_is_found():
    fixture = FIXTURE.replace("  unbounded:\n", "  unbounded:  # note\n")
    assert jobs_without_timeout(fixture) == ["unbounded"]


def test_workflows_with_either_yaml_extension_are_checked(tmp_path: Path):
    for name in ("a.yml", "b.yaml", "c.txt"):
        (tmp_path / name).write_text(FIXTURE)
    assert [path.name for path in workflow_files(tmp_path)] == ["a.yml", "b.yaml"]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_workflow_job_has_a_time_limit(path: Path):
    workflow = path.read_text()
    assert jobs(workflow), f"{path.name} has no jobs"
    assert jobs_without_timeout(workflow) == []


def pinned_label(label: str) -> bool:
    label = re.sub(r"\s+#.*$", "", label)
    return "${{" not in label and not label.endswith("-latest")


def matrix_values(job: str, key: str) -> list[str]:
    """The values of the matrix key `key`, from `key: value` or `key: [a, b]`."""
    values = []
    for value in re.findall(rf"^\s+(?:-\s+)?{re.escape(key)}:\s+(.+?)\s*$", job,
                            flags=re.MULTILINE):
        listed = re.fullmatch(r"\[(.*)\]", value)
        values += ([item.strip() for item in listed.group(1).split(",")]
                   if listed else [value])
    return values


def pinned_runner(job: str, label: str) -> bool:
    """A literal pinned label, or a matrix key whose values are all such labels."""
    matrix = re.fullmatch(r"\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}", label)
    if matrix is None:
        return pinned_label(label)
    values = matrix_values(job, matrix.group(1))
    return bool(values) and all(pinned_label(value) for value in values)


def floating_runner_labels(workflow: str) -> dict[str, str | None]:
    """Jobs whose `runs-on` is missing (None) or does not name a pinned image."""
    found = {}
    for name, job in jobs(workflow).items():
        match = re.search(r"^    runs-on: (.+?)\s*$", job, flags=re.MULTILINE)
        label = match.group(1) if match else None
        if label is None or not pinned_runner(job, label):
            found[name] = label
    return found


def test_a_floating_runner_label_is_found():
    fixture = FIXTURE.replace("ubuntu-24.04", "ubuntu-latest", 1)
    assert floating_runner_labels(fixture) == {"bounded": "ubuntu-latest"}


MATRIX_FIXTURE = """\
on: push
jobs:
  literal:
    strategy:
      matrix:
        include:
          - runner: ubuntu-24.04
          - runner: ubuntu-24.04-arm
    runs-on: ${{ matrix.runner }}
    timeout-minutes: 5
  listed:
    strategy:
      matrix:
        runner: [ubuntu-24.04, ubuntu-latest]
    runs-on: ${{ matrix.runner }}
    timeout-minutes: 5
  indirect:
    strategy:
      matrix:
        include:
          - runner: ${{ vars.RUNNER }}
    runs-on: ${{ matrix.runner }}
    timeout-minutes: 5
  variable:
    runs-on: ${{ vars.RUNNER }}
    timeout-minutes: 5
"""


def test_a_runner_from_a_variable_or_a_moving_matrix_value_is_found():
    assert floating_runner_labels(MATRIX_FIXTURE) == {
        "listed": "${{ matrix.runner }}",
        "indirect": "${{ matrix.runner }}",
        "variable": "${{ vars.RUNNER }}",
    }


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_job_names_a_pinned_runner_image(path: Path):
    # ubuntu-latest moved to 26.04 and changed the interpreter with no commit
    # here (#439, #442).
    workflow = path.read_text()
    assert floating_runner_labels(workflow) == {}
    # Also in matrix values; setup-python's `check-latest` is no runner label.
    assert not re.search(r"\w-latest\b", workflow.replace("check-latest:", ""))


DEV_LOCK = "python/requirements-dev.lock"


def locked_pins() -> dict[str, str]:
    lock = (ROOT / DEV_LOCK).read_text()
    return dict(re.findall(r"^([a-z0-9-]+)==(\S+)", lock, flags=re.MULTILINE))


def test_the_dev_lock_pins_every_dev_requirement():
    pins = locked_pins()
    for requirement in dev_extra():
        name = re.match(r"[A-Za-z0-9_.-]+", requirement).group(0).lower()
        assert name in pins, f"{DEV_LOCK} does not pin {name}"
        exact = re.fullmatch(r"[A-Za-z0-9_.-]+==(\S+)", requirement)
        if exact:
            assert pins[name] == exact.group(1), f"{DEV_LOCK} disagrees on {name}"


def test_the_gating_installs_use_the_dev_lock():
    constraint = f"--constraint {DEV_LOCK}"
    makefile = (ROOT / "Makefile").read_text()
    assert re.search(rf'^\tuv pip install .*{constraint} -e "python/\[dev\]"$',
                     makefile, flags=re.MULTILINE)
    ci = workflow_jobs("ci.yml")
    assert constraint in ci["test"]
    # test-arm64 and test-macos install with `make venv`.
    assert "run: make venv" in ci["test-arm64"]


def test_ci_tests_the_python_floor_and_the_newest_python():
    job = workflow_jobs("ci.yml")["python-versions"]
    # floor: bookworm's python3 (3.11.2) at the libc level that SUPPORT.md names.
    assert re.search(r"- leg: floor\n\s+container: debian:bookworm\n", job)
    assert "uv venv --python /usr/bin/python3 .venv" in job
    # latest: the newest CPython release, without the lock. The pinned uv
    # freezes its own CPython catalog, so setup-python resolves the version.
    assert re.search(r"- leg: latest\n\s+container: ''\n", job)
    setup = re.search(r"uses: actions/setup-python@[0-9a-f]{40} # v\S+\n(.*?)\n\n",
                      job, flags=re.DOTALL)
    assert setup, "the latest leg does not use a pinned actions/setup-python"
    assert "if: matrix.leg == 'latest'" in setup.group(1)
    assert "python-version: '3.x'" in setup.group(1)
    assert "check-latest: true" in setup.group(1)
    latest = re.search(r"if: matrix.leg == 'latest'\n(\s+run: .*?)\n\n", job,
                       flags=re.DOTALL)
    assert latest and "uv venv --python" in latest.group(1)
    assert "steps.python.outputs.python-path" in latest.group(1)
    assert "--managed-python" not in job
    assert DEV_LOCK not in latest.group(1)
    # A participant that runs bare python3 must get the venv in both legs.
    put_on_path = 'echo "$PWD/.venv/bin" >> "$GITHUB_PATH"'
    for leg in ("floor", "latest"):
        step = re.search(rf"name: Set up the {leg} Python environment\n.*?\n\n", job,
                         flags=re.DOTALL)
        assert step and put_on_path in step.group(0), leg
    assert "make build" in job and "ctest --test-dir build" in job
    assert re.search(r"pytest tests/ .*--ignore=tests/test_container.py", job,
                     flags=re.DOTALL)


def test_ci_tests_the_macos_development_host_on_a_pinned_toolchain():
    job = workflow_jobs("ci.yml")["test-macos"]
    assert re.search(r"^    runs-on: macos-\d+$", job, flags=re.MULTILINE)
    # A runner image update must not change the SDK unseen (traps.md,
    # "macOS 27.0 SDK"): select an explicit Xcode and export its SDK.
    assert re.search(r"sudo xcode-select -s /Applications/Xcode_[0-9.]+\.app", job)
    assert 'SDKROOT=$(xcrun --show-sdk-path)' in job
    assert '>> "$GITHUB_ENV"' in job
    assert "xcodebuild -version" in job and "xcrun --show-sdk-version" in job
    assert "brew install openssl@3" in job
    for step in ("make venv", "make build", "make test", "tools/determinism_gate.py"):
        assert step in job, step
    # The HTML browser checks skip on macOS.
    assert "SIL_TEST_CHROME" not in job


def test_support_names_macos_as_a_development_host_without_support():
    support = (ROOT / "SUPPORT.md").read_text()
    assert "macOS and Windows are not supported as native hosts." in support
    assert "### Development host" in support
    assert "`test-macos`" in support
    tier = support.split("### Development host", 1)[1].split("\n#", 1)[0]
    tier = " ".join(tier.split())  # line wraps do not matter
    for limit in ("release artifact", "determinism guarantee", "profiling",
                  "not a valid bit comparison"):
        assert limit in tier, limit
    # The build makes the shim dylib and test-macos runs its tests.
    assert "no Clock shim" not in tier
    assert "not a supported Clock-control path" in tier


def test_support_names_each_python_that_ci_tests():
    support = " ".join((ROOT / "SUPPORT.md").read_text().split())
    assert "not exercised" not in support
    for interpreter in ("Python 3.11.2", "Python 3.12 of the `ubuntu-24.04`",
                        "newest stable CPython", "`test-macos`"):
        assert interpreter in support, interpreter


def unpinned_uses(workflow: str) -> list[str]:
    """Each `uses:` that names a tag or branch, not a full commit SHA."""
    refs = re.findall(r"^\s*(?:-\s+)?uses:\s+(\S+)", workflow, flags=re.MULTILINE)
    return [ref for ref in refs if not re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", ref)]


def test_a_tag_pinned_action_is_found():
    fixture = FIXTURE + (
        "      - uses: actions/checkout@v4\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"
    )
    assert unpinned_uses(fixture) == ["actions/checkout@v4"]


def test_a_tag_pinned_action_after_extra_spaces_is_found():
    fixture = FIXTURE + "      - uses:   actions/checkout@v4\n"
    assert unpinned_uses(fixture) == ["actions/checkout@v4"]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_by_commit_sha(path: Path):
    # A moved tag must not run new code, least of all with release grants.
    assert unpinned_uses(path.read_text()) == []


def uv_versions(workflow: str) -> list[str | None]:
    """The `version:` of each setup-uv step, or None."""
    steps = re.findall(r"uses: astral-sh/setup-uv@.*\n((?:[ ]+(?!- )\S.*\n)*)", workflow)
    versions = []
    for step in steps:
        match = re.search(r'^[ ]+version: "(\d+\.\d+\.\d+)"$', step, flags=re.MULTILINE)
        versions.append(match.group(1) if match else None)
    return versions


def test_a_setup_uv_step_without_a_version_is_found():
    fixture = FIXTURE + (
        "      - uses: astral-sh/setup-uv@d4b2f3b6ecc6e67c4457f6d3e41ec42d3d0fcb86\n"
        "      - uses: astral-sh/setup-uv@d4b2f3b6ecc6e67c4457f6d3e41ec42d3d0fcb86\n"
        "        with:\n"
        '          version: "0.13.14"\n'
    )
    assert uv_versions(fixture) == [None, "0.13.14"]


def test_every_workflow_installs_one_pinned_uv_version():
    # A new uv release must not change dependency resolution in every PR at once.
    versions = {path.name: set(uv_versions(path.read_text())) for path in WORKFLOWS}
    found = set().union(*versions.values())
    assert None not in found, versions
    assert len(found) == 1, versions


def top_level(workflow: str, key: str) -> str | None:
    """The text of a top-level `key:` block, or None."""
    match = re.search(rf"^{key}:\n((?:  .*\n)+)", workflow, flags=re.MULTILINE)
    return match.group(1) if match else None


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_workflow_grants_only_read_access_by_default(path: Path):
    # Write grants belong to the jobs that need them (release.yml, docs-site.yml).
    assert top_level(path.read_text(), "permissions") == "  contents: read\n"


def test_dependabot_proposes_weekly_updates_of_the_action_pins():
    config = (ROOT / ".github" / "dependabot.yml").read_text()
    assert re.search(
        r'- package-ecosystem: "github-actions"\n'
        r'\s+directory: "/"\n'
        r'\s+schedule:\n'
        r'\s+interval: "weekly"\n', config)


CANCEL_ON_PR ="  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n"
# A shared group also cancels a pending run, so only a pull request shares
# one: each run on main keeps its `ci` result for the release tag gate.
PR_GROUP = "${{ github.event_name == 'pull_request' && github.ref || github.run_id }}"
# Pages publishes only the newest main; a tag run of release.yml has its own ref.
REF_GROUPED = {"docs-site.yml", "release.yml"}


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_a_new_pull_request_push_cancels_only_its_superseded_run(path: Path):
    key = "${{ github.ref }}" if path.name in REF_GROUPED else PR_GROUP
    expected = f"  group: {path.stem}-{key}\n{CANCEL_ON_PR}"
    assert top_level(path.read_text(), "concurrency") == expected
