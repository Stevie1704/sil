"""Multi-arch runtime image identity in the release metadata and notes."""

from __future__ import annotations

import fnmatch
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from release import PACKAGED_DOCS, main  # noqa: E402
from workflow_text import WORKFLOWS_DIR, workflow_jobs  # noqa: E402

INDEX = "sha256:" + "1" * 64
AMD64 = "sha256:" + "a" * 64
ARM64 = "sha256:" + "b" * 64
REFERENCE = f"ghcr.io/stevie1704/sil@{INDEX}"
REVISION = "0" * 40


def image_args(*platforms: str) -> list[str]:
    args = ["--image-reference", REFERENCE, "--image-digest", INDEX]
    for platform in platforms:
        args += ["--platform-digest", platform]
    return args


def bundle_args(tmp_path: Path) -> list[str]:
    """A release bundle with the native archive of each architecture."""
    bundle = tmp_path / "dist"
    bundle.mkdir(exist_ok=True)
    for architecture in ("x86_64", "aarch64"):
        (bundle / f"sil-native-dev-1.2.3-linux-{architecture}.tar.gz").write_bytes(b"")
    return ["--bundle", str(bundle)]


def test_release_metadata_gives_the_index_and_each_platform_digest(tmp_path: Path):
    output = tmp_path / "sil-release-1.2.3.json"

    status = main([
        "write-release-metadata", "--output", str(output),
        "--version", "1.2.3", "--source-revision", REVISION,
        *image_args(f"linux/amd64={AMD64}", f"linux/arm64={ARM64}"),
        *bundle_args(tmp_path),
    ])

    assert status == 0
    metadata = json.loads(output.read_text())
    assert metadata["image_reference"] == REFERENCE
    assert metadata["image_digest"] == INDEX
    assert metadata["image_platforms"] == {"linux/amd64": AMD64, "linux/arm64": ARM64}


def write_metadata(tmp_path: Path, *platforms: str) -> int:
    return main([
        "write-release-metadata", "--output", str(tmp_path / "release.json"),
        "--version", "1.2.3", "--source-revision", REVISION, *image_args(*platforms),
        *bundle_args(tmp_path),
    ])


def test_release_metadata_refuses_a_missing_platform(tmp_path: Path, capsys):
    assert write_metadata(tmp_path, f"linux/amd64={AMD64}") == 1
    assert "linux/arm64" in capsys.readouterr().err
    assert not (tmp_path / "release.json").exists()


def test_release_metadata_refuses_an_unknown_or_repeated_platform(tmp_path: Path):
    both = (f"linux/amd64={AMD64}", f"linux/arm64={ARM64}")
    assert write_metadata(tmp_path, *both, f"linux/riscv64={AMD64}") == 1
    assert write_metadata(tmp_path, *both, f"linux/arm64={AMD64}") == 1


def test_release_metadata_refuses_a_digest_that_is_not_sha256(tmp_path: Path, capsys):
    assert write_metadata(tmp_path, f"linux/amd64={AMD64}", "linux/arm64=pending") == 1
    assert "pending" in capsys.readouterr().err


def test_release_note_gives_each_platform_digest_and_says_to_pin_one(tmp_path: Path):
    output = tmp_path / "release-notes.md"

    status = main([
        "render-notes", "--template", str(ROOT / "docs" / "releases" / "template.md"),
        "--output", str(output), "--version", "1.2.3", "--source-revision", REVISION,
        *image_args(f"linux/amd64={AMD64}", f"linux/arm64={ARM64}"),
    ])

    assert status == 0
    lines = output.read_text().splitlines()
    assert any(INDEX in line for line in lines)
    for platform, digest in (("linux/amd64", AMD64), ("linux/arm64", ARM64)):
        assert any(platform in line and digest in line for line in lines), platform
    assert "pins one platform digest" in output.read_text()


def oci_index(*entries: tuple[str, str]) -> dict:
    manifests = []
    for platform, digest in entries:
        os_name, architecture = platform.split("/")
        manifests.append({
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "digest": digest,
            "size": 1234,
            "platform": {"architecture": architecture, "os": os_name},
        })
    return {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": manifests,
    }


def validate_index(tmp_path: Path, raw: str) -> int:
    path = tmp_path / "index.json"
    path.write_text(raw)
    return main([
        "validate-image-index", "--index", str(path),
        "--platform-digest", f"linux/amd64={AMD64}",
        "--platform-digest", f"linux/arm64={ARM64}",
    ])


def test_image_index_with_each_platform_image_is_accepted(tmp_path: Path):
    index = oci_index(("linux/arm64", ARM64), ("linux/amd64", AMD64))
    assert validate_index(tmp_path, json.dumps(index)) == 0


def test_image_index_that_selects_another_arm64_image_is_refused(tmp_path: Path, capsys):
    index = oci_index(("linux/amd64", AMD64), ("linux/arm64", AMD64))
    assert validate_index(tmp_path, json.dumps(index)) == 1
    assert "linux/arm64" in capsys.readouterr().err


def test_image_index_without_an_arm64_image_or_with_an_extra_image_is_refused(
    tmp_path: Path,
):
    only_amd64 = oci_index(("linux/amd64", AMD64))
    assert validate_index(tmp_path, json.dumps(only_amd64)) == 1
    extra = oci_index(("linux/amd64", AMD64), ("linux/arm64", ARM64),
                      ("linux/riscv64", "sha256:" + "c" * 64))
    assert validate_index(tmp_path, json.dumps(extra)) == 1


def test_unreadable_image_index_is_refused(tmp_path: Path):
    assert validate_index(tmp_path, "{not json") == 1


def test_release_workflow_builds_each_platform_image_on_its_own_runner():
    workflow = (WORKFLOWS_DIR / "release.yml").read_text()
    # A native build per architecture: no emulated build of the other one.
    assert "setup-qemu-action" not in workflow
    assert "--platform linux/amd64,linux/arm64" not in workflow
    for platform, runner in (("linux/amd64", "ubuntu-24.04"),
                             ("linux/arm64", "ubuntu-24.04-arm")):
        assert f"platform: {platform}\n            runner: {runner}\n" in workflow
    assert "push-by-digest=true" in workflow
    assert "docker buildx imagetools create" in workflow
    assert "tools/release.py validate-image-index" in workflow
    # The dry run before publication names its placeholder digests as such.
    assert "--image-digest pending --digests-pending" in workflow


def test_release_note_refuses_a_digest_that_is_not_sha256(tmp_path: Path, capsys):
    status = main([
        "render-notes", "--template", str(ROOT / "docs" / "releases" / "template.md"),
        "--output", str(tmp_path / "notes.md"), "--version", "1.2.3",
        "--source-revision", REVISION,
        *image_args(f"linux/amd64={AMD64}", "linux/arm64=sha256:short"),
    ])

    assert status == 1
    assert "sha256:short" in capsys.readouterr().err
    assert not (tmp_path / "notes.md").exists()


def test_release_note_accepts_pending_digests_only_when_asked(tmp_path: Path):
    def render(*extra: str) -> int:
        return main([
            "render-notes", "--template", str(ROOT / "docs" / "releases" / "template.md"),
            "--output", str(tmp_path / "notes.md"), "--version", "1.2.3",
            "--source-revision", REVISION, "--image-reference", REFERENCE,
            "--image-digest", "pending",
            "--platform-digest", "linux/amd64=pending",
            "--platform-digest", "linux/arm64=pending", *extra,
        ])

    assert render() == 1
    assert render("--digests-pending") == 0


def test_image_index_check_refuses_a_digest_that_is_not_sha256(tmp_path: Path, capsys):
    path = tmp_path / "index.json"
    # The index and the argument agree, so only the digest check can refuse it.
    path.write_text(json.dumps(oci_index(("linux/amd64", AMD64), ("linux/arm64", "short"))))

    status = main([
        "validate-image-index", "--index", str(path),
        "--platform-digest", f"linux/amd64={AMD64}",
        "--platform-digest", "linux/arm64=short",
    ])

    assert status == 1
    assert "'short'" in capsys.readouterr().err


def test_a_release_asks_for_one_approval_before_any_push():
    jobs = workflow_jobs("release.yml")
    assert [name for name, job in jobs.items() if "environment:" in job] == ["gate"]
    assert "environment:\n      name: release\n" in jobs["gate"]
    assert "Refuse to replace a published version" in jobs["gate"]
    assert "Refuse to replace" not in jobs["publish"]
    assert re.search(r"needs: \[.*\bgate\b.*\]", jobs["image"])
    assert re.search(r"needs: \[.*\bgate\b.*\]", jobs["publish"])


def test_the_published_index_is_checked_without_the_local_image_store():
    publish = workflow_jobs("release.yml")["publish"]
    assert "docker image inspect" not in publish
    assert "--format '{{json .Image}}'" in publish


def test_an_arm64_host_runs_the_arm64_image_of_the_version_tag():
    job = workflow_jobs("release.yml")["pull-arm64"]
    assert "runs-on: ubuntu-24.04-arm\n" in job
    assert re.search(r"needs: \[.*\bpublish\b.*\]", job)
    runs = [line for line in job.splitlines() if "docker run" in line]
    assert runs and not any("--platform" in line for line in runs)
    assert '"${IMAGE_NAME}:${VERSION}" -m)" = aarch64' in job


def test_image_index_with_docker_media_types_is_refused(tmp_path: Path, capsys):
    manifest_list = oci_index(("linux/amd64", AMD64), ("linux/arm64", ARM64))
    manifest_list["mediaType"] = (
        "application/vnd.docker.distribution.manifest.list.v2+json")
    assert validate_index(tmp_path, json.dumps(manifest_list)) == 1
    assert "manifest.list.v2" in capsys.readouterr().err

    docker_image = oci_index(("linux/amd64", AMD64), ("linux/arm64", ARM64))
    docker_image["manifests"][1]["mediaType"] = (
        "application/vnd.docker.distribution.manifest.v2+json")
    assert validate_index(tmp_path, json.dumps(docker_image)) == 1
    assert "linux/arm64" in capsys.readouterr().err


def test_the_platform_images_are_pushed_with_oci_media_types():
    image = workflow_jobs("release.yml")["image"]
    push = [line for line in image.splitlines() if "push-by-digest=true" in line]
    assert push and all("oci-mediatypes=true" in line for line in push)


def test_each_architecture_builds_its_runtime_image_once():
    jobs = workflow_jobs("release.yml")
    builders = [name for name, job in jobs.items() if "--target runtime" in job]
    # The image matrix has one leg per architecture; verify builds no image.
    assert builders == ["image"]


def test_release_note_links_support_at_its_tag(tmp_path: Path):
    output = tmp_path / "release-notes.md"
    assert main([
        "render-notes", "--template", str(ROOT / "docs" / "releases" / "template.md"),
        "--output", str(output), "--version", "1.2.3", "--source-revision", REVISION,
        *image_args(f"linux/amd64={AMD64}", f"linux/arm64={ARM64}"),
    ]) == 0

    text = output.read_text()
    # A published release note has no file beside it: a relative link 404s.
    assert "](../" not in text
    assert ("https://github.com/Stevie1704/sil/blob/v1.2.3/SUPPORT.md"
            "#across-machine-classes") in text


def release_trigger_paths() -> list[str]:
    """The `paths:` filter of the release workflow's pull_request trigger."""
    text = (WORKFLOWS_DIR / "release.yml").read_text()
    trigger = text.split("\n  pull_request:\n", 1)[1].split("\n  push:\n", 1)[0]
    return re.findall(r"^      - '([^']+)'$", trigger, flags=re.MULTILINE)


def test_a_pull_request_runs_the_release_builds_only_when_it_changes_their_inputs():
    paths = release_trigger_paths()
    # The Docker build stage copies these; the wheel packages the user docs.
    for source in ("Dockerfile", ".dockerignore", "CMakeLists.txt", "cmake/**",
                   "kernel/**", "shim/**", "source_scope/**", "include/**",
                   "python/**", "container/**", "examples/**",
                   "tests/CMakeLists.txt", "LICENSE", "NOTICE",
                   "THIRD-PARTY-NOTICES.md", "tools/release*.py",
                   "tools/install.sh", "tools/sil-skill.md",
                   "docs/releases/**", ".github/workflows/release.yml"):
        assert source in paths
    for source, _ in PACKAGED_DOCS.values():
        assert source in paths
    # Contributor docs are not release inputs.
    assert not [path for path in paths if path.startswith("docs/") and "*" in path
                and path != "docs/releases/**"]
    assert "docs/releasing.md" not in paths


def test_a_new_push_to_a_pull_request_cancels_its_release_run_but_never_a_tag_run():
    text = (WORKFLOWS_DIR / "release.yml").read_text()
    header = text.split("\njobs:\n", 1)[0]
    assert ("concurrency:\n"
            "  group: release-${{ github.ref }}\n"
            "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n") in header


def test_a_tag_publishes_only_a_commit_on_main_with_green_ci():
    verify = workflow_jobs("release.yml")["verify"]
    steps = verify.split("\n      - ")
    gate = next(step for step in steps if "merge-base --is-ancestor" in step)
    # It runs on a tag push, before any build and so before the approval.
    assert "if: github.event_name == 'push'" in gate
    assert steps.index(gate) < next(
        index for index, step in enumerate(steps) if "docker build" in step)
    assert 'git merge-base --is-ancestor "$GITHUB_SHA" origin/main' in gate
    # The whole ci run on main must pass, so a new ci job gates without a
    # change here; a pull request run of the same commit does not count.
    assert ("repos/$GITHUB_REPOSITORY/actions/workflows/ci.yml/runs"
            "?head_sha=$GITHUB_SHA&event=push") in gate
    assert ".conclusion" in gate and "success)" in gate
    assert "check-runs" not in gate
    # A merge commit starts ci and the tag run together: wait, but bounded.
    assert "deadline=$((SECONDS + " in gate
    assert "actions: read" in verify
    assert "checks: read" not in verify


def installed_sources() -> list[str]:
    """The checkout paths that cmake/install.cmake installs (dirs end in /)."""
    text = (ROOT / "cmake" / "install.cmake").read_text()
    sources = []
    for args in re.findall(r"install\((?:PROGRAMS|FILES|DIRECTORY)\s+(.*?)\bDESTINATION",
                           text, flags=re.DOTALL):
        sources += [token for token in args.split() if "${" not in token]
    return sources


def release_trigger_covers(path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if pattern.endswith("/**") and path.startswith(pattern[:-2]):
            return True
        if "/**" not in pattern and fnmatch.fnmatchcase(path, pattern):
            return True
    return False


def test_a_pull_request_runs_the_release_builds_when_it_changes_an_installed_file():
    sources = installed_sources()
    assert "tools/silschema.py" in sources
    patterns = release_trigger_paths()
    uncovered = [source for source in sources
                 if not release_trigger_covers(source, patterns)]
    assert uncovered == []


def build_stage() -> str:
    text = (ROOT / "Dockerfile").read_text()
    return text.split(" AS build\n", 1)[1].split(" AS runtime\n", 1)[0]


def test_a_pull_request_runs_the_release_builds_when_it_changes_a_copied_source():
    copied = re.findall(r"^COPY (?!--)(.+) \S+$", build_stage(), flags=re.MULTILINE)
    sources = [token for line in copied for token in line.split()]
    assert "step_client" in sources
    patterns = release_trigger_paths()
    # docs/, tests/ and tools/ are release inputs only in part: a pattern
    # inside the directory is enough here, the tests above check the parts.
    uncovered = [source for source in sources
                 if not release_trigger_covers(source, patterns)
                 and not any(pattern.startswith(source + "/") for pattern in patterns)]
    assert uncovered == []


def test_the_native_prefix_has_the_step_client_but_the_runtime_image_does_not():
    builds = re.findall(r"cmake --build /build --target ([^\\\n]+?) -j",
                        build_stage())
    # The runner targets that the runtime image copies are one build; the
    # development archive adds the Step client in a build of its own.
    assert len(builds) == 2
    assert "sil_step_client" not in builds[0].split()
    assert builds[1].split() == ["sil_step_client"]
    runtime = (ROOT / "Dockerfile").read_text().split(" AS runtime\n", 1)[1]
    assert "step_client" not in runtime
