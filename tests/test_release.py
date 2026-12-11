"""Release identity checks that do not require a registry or Docker daemon."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from release import (  # noqa: E402
    PACKAGED_DOCS,
    PACKAGED_EXAMPLES,
    REQUIRED_NATIVE_PATHS,
    ReleaseError,
    make_native_archive,
    project_version,
    stamp_python,
    tag_version,
    validate_release_title,
    validate_native_archive,
    validate_native_prefix,
)

VERSION = project_version(ROOT)


def test_project_version_is_a_release_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", project_version(ROOT))
    assert tag_version("v0.1.0") == "0.1.0"


def test_tag_convention_rejects_non_release_names():
    for tag in ("0.1.0", "v0.1", "v01.2.3", "v0.1.0-rc1"):
        with pytest.raises(ReleaseError):
            tag_version(tag)


def test_python_build_metadata_is_self_describing():
    from sil.build_info import metadata

    value = metadata()
    assert value["license"] == "Apache-2.0"
    assert value["source_repository"] == "https://github.com/Stevie1704/sil"
    assert value["source_revision"]
    assert value["version"] == VERSION


def test_stamp_python_does_not_mutate_the_checkout(tmp_path: Path):
    source = ROOT / "python" / "src" / "sil" / "release.json"
    before = source.read_bytes()
    destination = tmp_path / "python-release"

    stamp_python(ROOT, VERSION, "test-revision", destination)

    assert source.read_bytes() == before
    assert json.loads(
        (destination / "src" / "sil" / "release.json").read_text()
    )["source_revision"] == "test-revision"


@pytest.mark.parametrize("dockerfile", [
    "Dockerfile",
    "proofs/adas-closed-loop/Dockerfile",
    "proofs/adas-cost/Dockerfile",
    "proofs/adas-equivalence/Dockerfile",
    "proofs/osmp-qualification/Dockerfile",
])
def test_docker_build_has_release_inputs_before_stamping(tmp_path: Path, dockerfile: str):
    """Exercise stamping with only inputs copied before the Docker RUN.

    Later COPY instructions cannot satisfy the release build's inputs. The
    ADAS matrix uses the closed-loop image as its preparation environment.
    """
    copied = []
    instructions = (ROOT / dockerfile).read_text().replace("\\\n", " ").splitlines()
    for instruction in instructions:
        if instruction.startswith("RUN ") and "stamp-python" in instruction:
            break
        if instruction.startswith("COPY ") and "--from=" not in instruction:
            copied.extend(Path(source) for source in shlex.split(instruction)[1:-1]
                          if not source.startswith("--"))
    else:
        pytest.fail(f"{dockerfile} no longer invokes stamp-python")
    inputs = {"python", "LICENSE", "tools/sil-skill.md",
              *(source for source, _ in PACKAGED_DOCS.values()),
              *(f"examples/{name}" for name in PACKAGED_EXAMPLES)}
    staged = tmp_path / "src"
    for name in sorted(inputs):
        if not any(Path(name).is_relative_to(source) for source in copied):
            continue
        target = staged / name
        target.parent.mkdir(parents=True, exist_ok=True)
        source = ROOT / name
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copyfile(source, target)
    release = tmp_path / "release"
    stamp_python(staged, VERSION, "test-docker-inputs", release)
    examples = release / "src" / "sil" / "_examples"
    assert all((examples / name).is_dir() for name in PACKAGED_EXAMPLES)
    assert (examples / "library" / "adapter.py").is_file()
    assert (examples / "bundle" / "prepare.py").is_file()


def test_release_title_must_match_version():
    validate_release_title("0.1.0", "0.1.0")
    with pytest.raises(ReleaseError):
        validate_release_title("SiL 0.1.0", "0.1.0")


@pytest.fixture
def native_prefix(tmp_path: Path) -> Path:
    prefix = tmp_path / "prefix"
    files = (
        *REQUIRED_NATIVE_PATHS,
        "lib/libsil_clock_shim.so",
    )
    for relative in files:
        path = prefix / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if relative.endswith("release.json"):
            path.write_text(
                json.dumps(
                    {
                        "license": "Apache-2.0",
                        "source_repository": "https://github.com/Stevie1704/sil",
                        "source_revision": "test-revision",
                        "version": VERSION,
                    }
                )
            )
        else:
            path.write_text(relative)
    return prefix


@pytest.mark.parametrize("architecture", ["x86_64", "aarch64"])
def test_native_archive_is_complete_and_deterministic(
    tmp_path: Path, native_prefix: Path, architecture: str,
):
    first = tmp_path / "first.tar.gz"
    second = tmp_path / "second.tar.gz"
    make_native_archive(native_prefix, first, VERSION, architecture)
    make_native_archive(native_prefix, second, VERSION, architecture)
    assert first.read_bytes() == second.read_bytes()
    root = validate_native_archive(first, VERSION, architecture, "test-revision")
    assert root == f"sil-native-dev-{VERSION}-linux-{architecture}"


def test_native_archive_of_another_architecture_is_rejected(
    tmp_path: Path, native_prefix: Path,
):
    archive = tmp_path / "x86.tar.gz"
    make_native_archive(native_prefix, archive, VERSION, "x86_64")
    with pytest.raises(ReleaseError, match="linux-aarch64"):
        validate_native_archive(archive, VERSION, "aarch64")


@pytest.mark.parametrize("architecture", ["arm64", "amd64", "armv7l"])
def test_native_archive_refuses_an_unknown_architecture(
    tmp_path: Path, native_prefix: Path, architecture: str,
):
    with pytest.raises(ReleaseError, match="unknown native architecture"):
        make_native_archive(native_prefix, tmp_path / "a.tar.gz", VERSION, architecture)
    assert not (tmp_path / "a.tar.gz").exists()


@pytest.mark.parametrize("missing", [
    "include/sil/source_scope.h",
    "lib/libsil_source_scope.so",
    "lib/libsil_source_scope.so.1",
    "include/sil/step_client.h",
    "lib/libsil_step_client.a",
])
def test_native_release_rejects_missing_development_artifacts(
    tmp_path: Path, native_prefix: Path, missing: str,
):
    complete = tmp_path / "complete.tar.gz"
    make_native_archive(native_prefix, complete, VERSION, "x86_64")
    (native_prefix / missing).unlink(missing_ok=True)
    with pytest.raises(ReleaseError, match=missing):
        validate_native_prefix(native_prefix, VERSION)

    incomplete = tmp_path / "incomplete.tar.gz"
    with tarfile.open(complete) as source:
        with tarfile.open(incomplete, "w:gz") as target:
            for member in source.getmembers():
                if member.name.endswith("/" + missing):
                    continue
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
    with pytest.raises(ReleaseError, match=missing):
        validate_native_archive(incomplete, VERSION, "x86_64")


def test_runner_reports_the_project_version(sil_run):
    version = subprocess.run(
        [str(sil_run), "--version"], capture_output=True, text=True, check=True
    )
    info = subprocess.run(
        [str(sil_run), "--build-info"], capture_output=True, text=True, check=True
    )
    assert version.stdout == f"{VERSION}\n"
    assert json.loads(info.stdout)["version"] == VERSION


@pytest.mark.parametrize("symbol", ["GLIBC_2.38", "GLIBCXX_3.4.32"])
def test_native_symbol_gate_rejects_requirements_newer_than_bookworm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symbol: str,
):
    from release import validate_native_symbols

    library = tmp_path / "lib" / "extra.so"
    library.parent.mkdir()
    library.write_bytes(b"\x7fELF")
    # objdump is the external inspection boundary. These are the symbol
    # requirements of the published 0.2.0 runners reported in issue #310.
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs:
                        subprocess.CompletedProcess(args[0], 0,
                            stdout=f"0000 DF *UND* 0000 ({symbol}) imported\n"))
    with pytest.raises(ReleaseError, match=rf"extra.so.*{re.escape(symbol)}"):
        validate_native_symbols(tmp_path)


def test_native_symbol_gate_accepts_bookworm_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from release import validate_native_symbols

    (tmp_path / "sil-run").write_bytes(b"\x7fELF")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs:
                        subprocess.CompletedProcess(args[0], 0, stdout="""
0000 DF *UND* 0000 (GLIBC_2.9) imported
0000 DF *UND* 0000 (GLIBC_2.36) imported
0000 DF *UND* 0000 (GLIBCXX_3.4.9) imported
0000 DF *UND* 0000 (GLIBCXX_3.4.30) imported
0000 g DF .text 0000 GLIBC_2.99 defined_not_imported
"""))
    validate_native_symbols(tmp_path)


def test_native_symbol_gate_fails_when_elf_inspection_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from release import validate_native_symbols

    (tmp_path / "sil-run").write_bytes(b"\x7fELF")

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("objdump")

    monkeypatch.setattr(subprocess, "run", unavailable)
    with pytest.raises(ReleaseError, match="cannot inspect ELF symbols"):
        validate_native_symbols(tmp_path)


def test_native_symbol_gate_reports_the_unreadable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from release import validate_native_symbols

    library = tmp_path / "unreadable.so"
    library.write_bytes(b"\x7fELF")

    def unreadable(*args, **kwargs):
        raise PermissionError("permission denied")

    monkeypatch.setattr(Path, "open", unreadable)
    with pytest.raises(ReleaseError, match="unreadable.so.*permission denied"):
        validate_native_symbols(tmp_path)


def test_native_symbol_gate_leaves_non_numeric_abi_tags_to_the_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from release import validate_native_symbols

    (tmp_path / "sil-run").write_bytes(b"\x7fELF")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs:
                        subprocess.CompletedProcess(args[0], 0, stdout="""
0000 DF *UND* 0000 (GLIBC_PRIVATE) imported
0000 DF *UND* 0000 (GLIBC_ABI_DT_RELR) imported
"""))
    validate_native_symbols(tmp_path)


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    """The docs directory of a freshly stamped Python tree."""
    destination = tmp_path / "python-release"
    stamp_python(ROOT, VERSION, "test-revision", destination)
    return destination / "src" / "sil" / "_docs"


def test_stamp_python_packages_every_doc_listed_as_a_topic(docs: Path):
    topics = json.loads((docs / "topics.json").read_text())
    assert {"agent-guide", "step-protocol", "glossary", "support",
            "examples", "recording-queries", "ci"} <= set(topics)
    assert all(summary for summary in topics.values())
    assert {path.stem for path in docs.glob("*.md")} == set(topics)
    assert (docs / "step-protocol.md").read_text().startswith("# Step protocol\n")


def test_stamped_docs_link_each_other_and_the_release_for_the_rest(docs: Path):
    support = (docs / "support.md").read_text()
    assert "](library.md#when-the-clock-shim-applies)" in support
    assert (f"](https://github.com/Stevie1704/sil/blob/v{VERSION}/include/sil/participant.h)"
            in support)
    running = (docs / "running.md").read_text()
    assert "](step-protocol.md)" in running
    assert f"](https://github.com/Stevie1704/sil/blob/v{VERSION}/README.md)" in running
    # The task pages split from running.md (#447) ship with it.
    assert "](measuring.md)" in running
    # The diagnostics report contract ships with the commands that write it.
    assert "](diagnostics-report.md)" in (docs / "measuring.md").read_text()
    # So does the profile report contract of `sil profile`.
    assert "](profile-report.md" in (docs / "profiling.md").read_text()
    library = (docs / "library.md").read_text()
    assert "](../_examples/library/)" in library


def test_every_stamped_doc_link_resolves_in_the_package_or_the_release(docs: Path):
    for doc in docs.glob("*.md"):
        for target in re.findall(r"\]\(([^)]+)\)", doc.read_text()):
            if target.startswith(("https://", "http://", "mailto:", "#")):
                continue
            assert (docs / target.split("#")[0]).exists(), f"{doc.name}: {target}"


def test_every_doc_command_in_a_packaged_guide_has_a_topic(docs: Path):
    topics = json.loads((docs / "topics.json").read_text())
    for doc in docs.glob("*.md"):
        for topic in re.findall(r"sil\s+docs\s+([a-z][a-z-]*)", doc.read_text()):
            assert topic in topics, f"{doc.name}: sil docs {topic}"


@pytest.mark.parametrize("architecture", ["x86_64", "aarch64"])
def test_smoke_selects_the_archive_of_the_host_architecture(
    tmp_path: Path, native_prefix: Path, architecture: str,
):
    from release_smoke import find_native_archive

    for name in ("x86_64", "aarch64"):
        make_native_archive(native_prefix,
                            tmp_path / f"sil-native-dev-{VERSION}-linux-{name}.tar.gz",
                            VERSION, name)
    archive = find_native_archive(tmp_path, VERSION, architecture)
    assert archive.name == f"sil-native-dev-{VERSION}-linux-{architecture}.tar.gz"


def test_smoke_fails_when_the_host_architecture_has_no_archive(
    tmp_path: Path, native_prefix: Path,
):
    from release_smoke import SmokeError, find_native_archive

    make_native_archive(native_prefix,
                        tmp_path / f"sil-native-dev-{VERSION}-linux-x86_64.tar.gz",
                        VERSION, "x86_64")
    with pytest.raises(SmokeError, match=f"sil-native-dev-{VERSION}-linux-aarch64.tar.gz"):
        find_native_archive(tmp_path, VERSION, "aarch64")



IMAGE_DIGEST = "sha256:" + "1" * 64
IMAGE_REFERENCE = f"ghcr.io/stevie1704/sil@{IMAGE_DIGEST}"
PLATFORM_DIGESTS = {"linux/amd64": "sha256:" + "a" * 64,
                    "linux/arm64": "sha256:" + "b" * 64}


def _bundle_with_archives(tmp_path: Path, architectures: tuple[str, ...]) -> Path:
    bundle = tmp_path / "dist"
    bundle.mkdir()
    for architecture in architectures:
        name = f"sil-native-dev-{VERSION}-linux-{architecture}.tar.gz"
        (bundle / name).write_bytes(architecture.encode())
    return bundle


def test_release_metadata_lists_the_native_archive_of_each_architecture(tmp_path: Path):
    from release import write_release_metadata

    bundle = _bundle_with_archives(tmp_path, ("x86_64", "aarch64"))
    output = write_release_metadata(
        tmp_path / "sil-release.json", VERSION, "test-revision",
        IMAGE_REFERENCE, IMAGE_DIGEST, PLATFORM_DIGESTS, bundle,
    )
    archives = json.loads(output.read_text())["native_archives"]
    # The SHA-256 of the literal bytes b"x86_64" and b"aarch64" (shasum -a 256).
    assert archives == [
        {"architecture": "x86_64",
         "file": f"sil-native-dev-{VERSION}-linux-x86_64.tar.gz",
         "sha256": "7520b5a1b312efde4fd7e2793ef4bc0cf8f1c235f778d203ab7216a0e31b3880"},
        {"architecture": "aarch64",
         "file": f"sil-native-dev-{VERSION}-linux-aarch64.tar.gz",
         "sha256": "ac257dd72ce8d4d5e988d4a1c823e6c19b848de2dd211c5c0c0d1147c55dba45"},
    ]


def test_release_metadata_requires_every_native_archive(tmp_path: Path):
    from release import write_release_metadata

    bundle = _bundle_with_archives(tmp_path, ("x86_64",))
    with pytest.raises(ReleaseError, match="linux-aarch64.tar.gz"):
        write_release_metadata(
            tmp_path / "sil-release.json", VERSION, "test-revision",
            IMAGE_REFERENCE, IMAGE_DIGEST, PLATFORM_DIGESTS, bundle,
        )
    assert not (tmp_path / "sil-release.json").exists()


def test_smoke_fails_when_source_scopes_do_not_refuse_an_arm64_host(tmp_path: Path):
    from release_smoke import SmokeError, smoke_source_scopes_for

    def captures(args):
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    with pytest.raises(SmokeError, match="did not refuse"):
        smoke_source_scopes_for("aarch64", tmp_path, captures)


def test_smoke_accepts_the_source_scope_refusal_on_an_arm64_host(tmp_path: Path):
    from release_smoke import smoke_source_scopes_for

    def refuses(args):
        return subprocess.CompletedProcess(
            args, 1, stdout="",
            stderr="sil profile: source scopes need Linux x86-64/glibc; "
                   "this host is Linux aarch64 glibc\n")

    smoke_source_scopes_for("aarch64", tmp_path, refuses)
