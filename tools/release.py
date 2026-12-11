#!/usr/bin/env python3
"""Build, validate, and package the artifacts of a SiL release.

This module deliberately uses only the Python standard library.  It is used
from GitHub Actions before the wheel (and its dependencies) are installed, and
from the Docker build while the source checkout is still only build input.
The version in ``python/pyproject.toml`` is the one release source of truth.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
import posixpath
import re
import shutil
import string
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from email import policy
from email.parser import Parser
from pathlib import Path

REPOSITORY = "https://github.com/Stevie1704/sil"
LICENSE = "Apache-2.0"
VERSION_PATTERN = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
TAG_PATTERN = re.compile(r"v(" + VERSION_PATTERN.pattern[:-2] + r")\Z")
# The runtime image is one OCI index with one image for each of these.
IMAGE_PLATFORMS = ("linux/amd64", "linux/arm64")
DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
PENDING_DIGEST = "pending"


class ReleaseError(RuntimeError):
    """A release input is malformed or an artifact is incomplete."""


def fail(message: str) -> ReleaseError:
    return ReleaseError(message)


def project_version(root: Path) -> str:
    """Read and validate the single version declared by the Python project."""
    pyproject = root / "python" / "pyproject.toml"
    try:
        document = tomllib.loads(pyproject.read_text())
        version = document["project"]["version"]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        raise fail(f"cannot read project version from {pyproject}: {exc}") from exc
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise fail(f"project version is not a release semantic version: {version!r}")
    return version


def checked_version(root: Path, requested: str | None) -> str:
    version = project_version(root)
    if requested is not None and requested != version:
        raise fail(
            f"requested version {requested!r} does not match project version {version!r}"
        )
    return version


def tag_version(tag: str) -> str:
    match = TAG_PATTERN.fullmatch(tag)
    if not match:
        raise fail(f"tag {tag!r} must match vMAJOR.MINOR.PATCH")
    return match.group(1)


def source_metadata(version: str, revision: str) -> dict[str, str]:
    if not VERSION_PATTERN.fullmatch(version):
        raise fail(f"artifact version is not a release semantic version: {version!r}")
    if not revision:
        raise fail("source revision must not be empty")
    return {
        "license": LICENSE,
        "source_repository": REPOSITORY,
        "source_revision": revision,
        "version": version,
    }


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


# The user docs `sil docs` serves: topic -> (source in the checkout, summary).
# Contributor material (ADRs, proposals, research, releasing) stays out.
PACKAGED_DOCS = {
    "agent-guide": ("docs/agent-guide.md",
                    "start here: onboard a system under test with SiL, step by step"),
    "getting-started": ("docs/getting-started.md",
                        "run the ACC example or install a staged release"),
    "first-run": ("docs/first-run.md",
                  "the shortest path to a passing sil check for a Native "
                  "library, a C/C++ vECU or an FMU"),
    "examples": ("docs/examples.md",
                 "copy installed adapters, bindings and preparation examples"),
    "running": ("docs/running.md",
                "the Run contract and exit codes, Manifest validation, "
                "Participant scaffolds, Recording reading"),
    "provenance": ("docs/provenance.md",
                   "the provenance side-car of a Run and the managed-platform "
                   "example"),
    "failure-report": ("docs/failure-report.md",
                       "the failure report of a failed Run"),
    "process-participants": ("docs/process-participants.md",
                             "Process participant command and descendants, "
                             "the Clock shim"),
    "channels": ("docs/channels.md",
                 "shared-memory Channel Transport, record modes, bounded "
                 "subscriber routes"),
    "measuring": ("docs/measuring.md",
                  "measure and benchmark Runs, HTML reports, what the "
                  "measurements mean"),
    "profiling": ("docs/profiling.md",
                  "sil profile: profile a Run, source scopes, profiling tools"),
    "diagnostics-report": ("docs/diagnostics-report.md",
                           "the Run diagnostics and benchmark report contracts"),
    "profile-report": ("docs/profile-report.md",
                       "sil profile: CPU and heap capture, the profile report "
                       "contract, offline render"),
    "step-protocol": ("docs/step-protocol.md",
                      "the JSON-lines protocol of a Process participant"),
    "fmi": ("docs/fmi.md",
            "import and inspect an FMU, bind variables, connect network terminals"),
    "recorded-input": ("docs/recorded-input.md",
                       "convert CSV data and replay it into an FMU"),
    "fmu-coupling": ("docs/fmu-coupling.md",
                     "couple FMUs through Channels or replace one with replay"),
    "library": ("docs/library.md", "bring an existing C library into a Run"),
    "adas-reference": ("docs/adas-reference.md",
                       "run a C application through the Native ABI and compare it"),
    "replay": ("docs/replay.md",
               "select a replay window, warm up a target, replay long Recordings"),
    "comparison": ("docs/comparison.md",
                   "compare outputs against a reference trajectory"),
    "recording-queries": ("docs/recording-queries.md",
                          "bounded fields, summaries and event search in Recordings"),
    "visualization": ("docs/visualization.md",
                      "export a Recording as an indexed MCAP for viewers such "
                      "as Foxglove"),
    "regression-bundles": ("docs/regression-bundles.md",
                           "seal and run regression cases and matrices"),
    "ci": ("docs/ci.md",
           "run a sealed regression matrix in GitHub Actions with the pinned image"),
    "container": ("docs/container.md", "run one Manifest in a Linux container"),
    "kubernetes": ("docs/kubernetes.md",
                   "run a Kubernetes Job: fetch inputs, run, upload outputs"),
    "glossary": ("GLOSSARY.md", "the domain terms SiL uses"),
    "support": ("SUPPORT.md",
                "supported machine class, compatibility policy, determinism scope"),
}
PACKAGED_TOPICS = {source: topic for topic, (source, _) in PACKAGED_DOCS.items()}
PACKAGED_EXAMPLES = {
    "library": "C library bindings, multi-port adapter and replay windows",
    "bundle": "prepare library, FMU replay and coupling regression bundles",
    "csv": "convert CSV signals and replay them into a Process participant",
    "fmu": "single-FMU mapping, stimulus and Manifest",
    "fmu-replay": "build a small FMU and compare replay with a reference",
    "fmu-coupling": "coupling and substitution documents",
    "fmu-numeric": "numeric FMU replay mappings and reference inputs",
    "fmu-array": "fixed-size array replay and coupling documents",
    "compare": "comparison contract and reference trajectory",
    "adas-reference": "Native and Process adapters, maneuvers and FMU sources",
    "managed-platform": "one Run with external provenance and an execution record",
    "step-client": "a C Process participant on the Step client",
}
# Include source inputs only; local builds and Python caches are not examples.
EXAMPLE_SUFFIXES = {".py", ".c", ".h", ".csv", ".json", ".xml", ".sh", ".txt"}
MARKDOWN_LINK = re.compile(r"\]\(([^)\s]+)\)")
URL_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


def packaged_link(root: Path, source: str, target: str, version: str) -> str:
    """Link to installed docs/examples, or optional material at the release tag."""
    if target.startswith("#") or URL_SCHEME.match(target):
        return target
    path, hash_sign, fragment = target.partition("#")
    linked = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
    if linked in PACKAGED_TOPICS:
        return f"{PACKAGED_TOPICS[linked]}.md{hash_sign}{fragment}"
    if linked.startswith("examples/") and linked.split("/")[1] in PACKAGED_EXAMPLES:
        return f"../_examples/{linked.removeprefix('examples/')}" + (
            "/" if path.endswith("/") else "") + f"{hash_sign}{fragment}"
    kind = "tree" if (root / linked).is_dir() else "blob"
    slash = "/" if path.endswith("/") else ""
    return f"{REPOSITORY}/{kind}/v{version}/{linked}{slash}{hash_sign}{fragment}"


def stamp_docs(root: Path, version: str, package: Path) -> None:
    """Copy the user docs and their topic index into the sil package.

    Links to packaged docs and examples stay relative. Other links point at
    the release tag, so they show the files of this version.
    """
    docs = package / "_docs"
    docs.mkdir(parents=True)
    for topic, (source, _) in PACKAGED_DOCS.items():
        text = MARKDOWN_LINK.sub(
            lambda link: f"]({packaged_link(root, source, link[1], version)})",
            (root / source).read_text())
        (docs / f"{topic}.md").write_text(text)
    # Not write_json: `sil docs` lists the topics in this order.
    index = {topic: summary for topic, (_, summary) in PACKAGED_DOCS.items()}
    (docs / "topics.json").write_text(json.dumps(index, indent=2) + "\n")


def stamp_examples(root: Path, package: Path) -> None:
    """Ship editable user examples with the same layout as their guides."""
    destination = package / "_examples"
    for name in PACKAGED_EXAMPLES:
        source = root / "examples" / name
        for path in sorted(source.rglob("*")):
            if (path.is_file() and path.suffix in EXAMPLE_SUFFIXES
                    and "__pycache__" not in path.parts):
                target = destination / name / path.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
    # The ADAS FMU packager carries SiL's license into the archive it creates.
    shutil.copyfile(root / "LICENSE", destination / "adas-reference" / "LICENSE")
    write_json(destination / "topics.json", PACKAGED_EXAMPLES)


def command_rows(cli, group, path: str) -> list[str]:
    """One Markdown table row for each command under `group` of `sil`."""
    rows = []
    for name, entry in group.commands.items():
        if isinstance(entry, cli.Group):
            rows += command_rows(cli, entry, f"{path} {name}")
        else:
            rows.append(f"| `{path} {name}` | {entry.summary} |")
    return rows


def stamp_skill(root: Path, version: str, package: Path) -> None:
    """Write the agent skill of this version into the sil package.

    Its command table comes from `cli.ROOT` of the stamped tree, so it names
    exactly the commands that this version has.
    """
    # cli.py imports only the standard library, so it loads without its package.
    spec = importlib.util.spec_from_file_location("sil_release_cli", package / "cli.py")
    cli = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = cli  # dataclasses look up their module here
    try:
        spec.loader.exec_module(cli)
    finally:
        del sys.modules[spec.name]
    text = string.Template((root / "tools" / "sil-skill.md").read_text()).substitute(
        version=version, commands="\n".join(command_rows(cli, cli.ROOT, cli.PROG)))
    skill = package / "_skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text(text)


INSTALLER_DEFAULT = 'DEFAULT_VERSION=""\n'


def stamp_installer(root: Path, version: str, output: Path) -> Path:
    """Write tools/install.sh with `version` as its default release."""
    version = checked_version(root, version)
    text = (root / "tools" / "install.sh").read_text()
    if text.count(INSTALLER_DEFAULT) != 1:
        raise fail("tools/install.sh must contain exactly one empty DEFAULT_VERSION line")
    output.write_text(text.replace(INSTALLER_DEFAULT, f'DEFAULT_VERSION="{version}"\n'))
    output.chmod(0o755)
    return output


def stamp_python(
    root: Path, version: str, revision: str, output_dir: Path
) -> Path:
    """Copy and stamp the Python tree without mutating the checkout."""
    version = checked_version(root, version)
    source_dir = root / "python"
    shutil.copytree(source_dir, output_dir)
    package = output_dir / "src" / "sil"
    stamp_docs(root, version, package)
    stamp_examples(root, package)
    stamp_skill(root, version, package)
    destination = package / "release.json"
    write_json(destination, source_metadata(version, revision))
    return destination


def read_release_metadata(raw: str | bytes, context: str) -> dict[str, str]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise fail(f"{context}: invalid release.json: {exc}") from exc
    if not isinstance(value, dict):
        raise fail(f"{context}: release.json must contain an object")
    required = {"license", "source_repository", "source_revision", "version"}
    if set(value) != required or any(not isinstance(value[key], str) for key in required):
        raise fail(f"{context}: release.json must contain exactly {sorted(required)}")
    return value


def assert_metadata(
    value: dict[str, str], version: str, revision: str | None, context: str
) -> None:
    expected = source_metadata(version, revision) if revision is not None else None
    if value["version"] != version:
        raise fail(f"{context}: version {value['version']!r} != {version!r}")
    if value["license"] != LICENSE:
        raise fail(f"{context}: license is {value['license']!r}, not {LICENSE!r}")
    if value["source_repository"] != REPOSITORY:
        raise fail(f"{context}: unexpected source repository {value['source_repository']!r}")
    if expected is not None and value != expected:
        raise fail(f"{context}: source metadata does not match the release revision")


def _metadata_message(raw: str, context: str):
    message = Parser(policy=policy.default).parsestr(raw)
    version = message.get("Version")
    if version is None:
        raise fail(f"{context}: distribution metadata has no Version field")
    license_expression = message.get("License-Expression") or message.get("License")
    if license_expression != LICENSE:
        raise fail(f"{context}: distribution license is {license_expression!r}")
    repository = message.get_all("Project-URL", [])
    if not any(REPOSITORY in item for item in repository):
        raise fail(f"{context}: distribution metadata has no repository URL")
    return message, version


def _wheel_release(wheel: Path) -> tuple[dict[str, str], str]:
    context = f"wheel {wheel.name}"
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        metadata_names = sorted(
            name for name in names if name.endswith(".dist-info/METADATA")
        )
        if len(metadata_names) != 1:
            raise fail(f"{context}: expected one dist-info/METADATA")
        if "sil/release.json" not in names:
            raise fail(f"{context}: missing sil/release.json")
        docs = {"sil/_docs/topics.json", *(f"sil/_docs/{topic}.md" for topic in PACKAGED_DOCS)}
        if not docs <= names:
            raise fail(f"{context}: missing packaged docs {sorted(docs - names)}")
        if "sil/_skill/SKILL.md" not in names:
            raise fail(f"{context}: missing sil/_skill/SKILL.md")
        examples = {"sil/_examples/topics.json", "sil/_examples/library/adapter.py",
                    "sil/_examples/library/binding.py", "sil/_examples/library/ports.py",
                    "sil/_examples/library/gap_binding.py",
                    "sil/_examples/bundle/prepare.py",
                    "sil/_examples/adas-reference/LICENSE"}
        if not examples <= names:
            raise fail(f"{context}: missing packaged examples {sorted(examples - names)}")
        for directory in PACKAGED_EXAMPLES:
            if not any(name.startswith(f"sil/_examples/{directory}/") for name in names):
                raise fail(f"{context}: missing packaged example {directory}")
        message, version = _metadata_message(
            archive.read(metadata_names[0]).decode(), context
        )
        release = read_release_metadata(archive.read("sil/release.json"), context)
        for required in ("sil/__init__.py", "LICENSE", "NOTICE"):
            if not any(name == required or name.endswith("/" + required) for name in names):
                raise fail(f"{context}: missing {required}")
        return release, version


def _sdist_release(sdist: Path) -> tuple[dict[str, str], str]:
    context = f"sdist {sdist.name}"
    with tarfile.open(sdist, "r:gz") as archive:
        names = [member.name for member in archive.getmembers()]
        metadata_names = [name for name in names if name.endswith("/pyproject.toml")]
        release_names = [name for name in names if name.endswith("/src/sil/release.json")]
        if len(metadata_names) != 1 or len(release_names) != 1:
            raise fail(f"{context}: missing pyproject.toml or src/sil/release.json")
        pyproject = tomllib.loads(archive.extractfile(metadata_names[0]).read().decode())
        version = pyproject.get("project", {}).get("version")
        release = read_release_metadata(
            archive.extractfile(release_names[0]).read(), context
        )
        for suffix in ("/LICENSE", "/NOTICE"):
            if not any(name.endswith(suffix) for name in names):
                raise fail(f"{context}: missing {suffix[1:]}")
        return release, version


def validate_distributions(
    root: Path, dist: Path, version: str, revision: str | None
) -> list[Path]:
    version = checked_version(root, version)
    wheels = sorted(dist.glob(f"sil-{version}-*.whl"))
    sdists = sorted(dist.glob(f"sil-{version}.tar.gz"))
    if len(wheels) != 1:
        raise fail(f"expected exactly one sil-{version}-*.whl in {dist}")
    if len(sdists) != 1:
        raise fail(f"expected exactly one sil-{version}.tar.gz in {dist}")
    for artifact, reader in ((wheels[0], _wheel_release), (sdists[0], _sdist_release)):
        metadata, artifact_version = reader(artifact)
        if artifact_version != version:
            raise fail(f"{artifact.name}: metadata version {artifact_version!r} != {version!r}")
        assert_metadata(metadata, version, revision, artifact.name)
    return [wheels[0], sdists[0]]


REQUIRED_NATIVE_PATHS = (
    "bin/sil-run",
    "bin/sil-run-diagnostics",
    "bin/sil-diagnostics-launcher",
    "bin/silschema",
    "bin/_sil_schema_types.py",
    "include/sil/arena.h",
    "include/sil/clock_region.h",
    "include/sil/participant.h",
    "include/sil/source_scope.h",
    "include/sil/step_client.h",
    "lib/libsil_source_scope.so",
    "lib/libsil_source_scope.so.1",
    "lib/libsil_step_client.a",
    "share/licenses/sil/LICENSE",
    "share/licenses/sil/NOTICE",
    "share/licenses/sil/THIRD-PARTY-NOTICES.md",
    "share/sil/release.json",
)


# The `uname -m` names of the Linux machine classes with a native archive.
NATIVE_ARCHITECTURES = ("x86_64", "aarch64")


def validate_native_prefix(
    prefix: Path, version: str, revision: str | None = None
) -> None:
    for relative in REQUIRED_NATIVE_PATHS:
        if not (prefix / relative).is_file():
            raise fail(f"native prefix is missing {relative}")
    if not (prefix / "lib" / "libsil_clock_shim.so").is_file():
        raise fail("native prefix is missing libsil_clock_shim.so")
    metadata = read_release_metadata(
        (prefix / "share/sil/release.json").read_text(), "native prefix"
    )
    assert_metadata(metadata, version, revision, "native prefix")


def _tar_add(archive: tarfile.TarFile, path: Path, name: str) -> None:
    info = archive.gettarinfo(str(path), arcname=name)
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = 0
    if info.isreg():
        with path.open("rb") as source:
            archive.addfile(info, source)
    else:
        archive.addfile(info)


def native_archive_root(version: str, architecture: str) -> str:
    """The archive root name, also the file name without `.tar.gz`."""
    if architecture not in NATIVE_ARCHITECTURES:
        raise fail(
            f"unknown native architecture {architecture!r}; "
            f"expected one of {', '.join(NATIVE_ARCHITECTURES)}"
        )
    return f"sil-native-dev-{version}-linux-{architecture}"


def native_archive_path(bundle: Path, version: str, architecture: str) -> Path:
    """Where a release bundle keeps the native archive of one architecture."""
    return bundle / f"{native_archive_root(version, architecture)}.tar.gz"


def make_native_archive(
    prefix: Path, output: Path, version: str, architecture: str
) -> Path:
    """Create a deterministic Linux development archive for one architecture."""
    root_name = native_archive_root(version, architecture)
    validate_native_prefix(prefix, version)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("wb") as stream:
        with gzip.GzipFile(
            filename="", fileobj=stream, mode="wb", mtime=0
        ) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                directories = sorted(
                    (path for path in prefix.rglob("*") if path.is_dir()),
                    key=lambda path: path.relative_to(prefix).as_posix(),
                )
                files = sorted(
                    (path for path in prefix.rglob("*") if not path.is_dir()),
                    key=lambda path: path.relative_to(prefix).as_posix(),
                )
                _tar_add(archive, prefix, root_name)
                for path in directories:
                    relative = path.relative_to(prefix).as_posix()
                    _tar_add(archive, path, f"{root_name}/{relative}")
                for path in files:
                    relative = path.relative_to(prefix).as_posix()
                    _tar_add(archive, path, f"{root_name}/{relative}")
    return output


def validate_native_archive(
    archive_path: Path, version: str, architecture: str,
    revision: str | None = None,
) -> str:
    expected_root = native_archive_root(version, architecture)
    context = f"native archive {archive_path.name}"
    with tarfile.open(archive_path, "r:gz") as archive:
        members = archive.getmembers()
        if not members:
            raise fail(f"{context}: archive is empty")
        roots = {member.name.split("/", 1)[0] for member in members}
        if len(roots) != 1:
            raise fail(f"{context}: expected one archive root")
        root = next(iter(roots))
        if root != expected_root:
            raise fail(f"{context}: archive root {root!r} != {expected_root!r}")
        names = {member.name.removeprefix(root + "/") for member in members}
        for required in REQUIRED_NATIVE_PATHS:
            if required not in names:
                raise fail(f"{context}: missing {required}")
        if "lib/libsil_clock_shim.so" not in names:
            raise fail(f"{context}: missing the installed Clock shim library")
        metadata_member = archive.extractfile(f"{root}/share/sil/release.json")
        assert metadata_member is not None
        metadata = read_release_metadata(metadata_member.read(), context)
        assert_metadata(metadata, version, revision, context)
        return root


def validate_native_symbols(prefix: Path) -> None:
    """Reject numeric ELF imports newer than bookworm, including helpers.

    Run on Linux with binutils installed. Non-ELF files (headers, scripts,
    notices and metadata) do not have dynamic symbol requirements.
    """
    for path in sorted(prefix.rglob("*")):
        try:
            if path.is_file():
                _validate_elf_symbols(path)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise fail(f"cannot inspect ELF symbols in {path}: {exc}") from exc


def _validate_elf_symbols(path: Path) -> None:
    with path.open("rb") as stream:
        if stream.read(4) != b"\x7fELF":
            return
    report = subprocess.run(
        ["objdump", "--dynamic-syms", str(path)],
        capture_output=True, text=True, check=True,
    )
    limits = {"GLIBC": (2, 36), "GLIBCXX": (3, 4, 30)}
    for line in report.stdout.splitlines():
        if "*UND*" not in line:
            continue
        for symbol in re.findall(r"\bGLIBC(?:XX)?_[A-Za-z0-9_.]+", line):
            family, _, version = symbol.partition("_")
            # Non-numeric ABI tags cannot be ordered as versions. The
            # bookworm Run smoke checks dynamic-loader compatibility.
            if not re.fullmatch(r"\d+(?:\.\d+)+", version):
                continue
            if tuple(map(int, version.split("."))) > limits[family]:
                limit = ".".join(map(str, limits[family]))
                raise fail(
                    f"{path} requires {symbol}; "
                    f"Debian bookworm provides at most {family}_{limit}"
                )


def validate_runner(runner: Path, version: str, revision: str | None = None) -> None:
    try:
        report = subprocess.run(
            [str(runner), "--version"], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise fail(f"cannot run {runner} --version: {exc}") from exc
    if report.stdout.strip() != version or report.stderr:
        raise fail(
            f"runner version report {report.stdout.strip()!r} does not equal {version!r}"
        )
    try:
        info = json.loads(
            subprocess.run(
                [str(runner), "--build-info"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise fail(f"cannot read {runner} build metadata: {exc}") from exc
    metadata = read_release_metadata(json.dumps(info), f"runner {runner}")
    assert_metadata(metadata, version, revision, f"runner {runner}")


def validate_image(image: str, version: str, revision: str | None = None) -> dict:
    try:
        report = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            text=True,
            check=True,
        )
        document = json.loads(report.stdout)[0]
    except (OSError, ValueError, IndexError, subprocess.CalledProcessError) as exc:
        raise fail(f"cannot inspect image {image}: {exc}") from exc
    labels = document.get("Config", {}).get("Labels") or {}
    if labels.get("org.opencontainers.image.version") != version:
        raise fail(f"image version label does not equal {version!r}")
    if labels.get("org.opencontainers.image.licenses") != LICENSE:
        raise fail("image does not carry the Apache-2.0 license label")
    if labels.get("org.opencontainers.image.source") != REPOSITORY:
        raise fail("image source label does not identify the repository")
    if revision is not None and labels.get("org.opencontainers.image.revision") != revision:
        raise fail("image source revision label does not match the release")
    return document


def render_notes(template: Path, output: Path, values: dict[str, str]) -> Path:
    text = template.read_text()
    for key, value in values.items():
        text = text.replace("@" + key + "@", value)
    unresolved = sorted(set(re.findall(r"@[A-Z_]+@", text)))
    if unresolved:
        raise fail(f"release notes contain unresolved placeholders: {', '.join(unresolved)}")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text)
    return output


def validate_release_title(title: str, version: str) -> None:
    if title != version:
        raise fail(f"release title {title!r} does not equal version {version!r}")


def native_archive_entries(bundle: Path, version: str) -> list[dict[str, str]]:
    """One entry per machine class; a release must carry every archive."""
    entries = []
    for architecture in NATIVE_ARCHITECTURES:
        archive = native_archive_path(bundle, version, architecture)
        if not archive.is_file():
            raise fail(f"release bundle {bundle} has no {archive.name}")
        entries.append({
            "architecture": architecture,
            "file": archive.name,
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        })
    return entries


def write_release_metadata(
    output: Path,
    version: str,
    revision: str,
    image_reference: str,
    image_digest: str,
    platform_digests: dict[str, str],
    bundle: Path,
) -> Path:
    value = source_metadata(version, revision)
    value.update(
        {
            "image_reference": image_reference,
            "image_digest": image_digest,
            "image_platforms": platform_digests,
        }
    )
    value["native_archives"] = native_archive_entries(bundle, version)
    write_json(output, value)
    return output


OCI_INDEX_MEDIA_TYPE = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST_MEDIA_TYPE = "application/vnd.oci.image.manifest.v1+json"


def validate_image_index(raw: str, platform_digests: dict[str, str]) -> None:
    """Check that an OCI index selects exactly the given image for each platform."""
    try:
        index = json.loads(raw)
        manifests = index["manifests"]
        selected = {
            f"{entry['platform']['os']}/{entry['platform']['architecture']}": entry["digest"]
            for entry in manifests
        }
        media_types = {
            f"{entry['platform']['os']}/{entry['platform']['architecture']}":
                entry.get("mediaType")
            for entry in manifests
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise fail(f"cannot read the image index: {exc!r}") from exc
    if index.get("mediaType") != OCI_INDEX_MEDIA_TYPE:
        raise fail(
            f"the image index has media type {index.get('mediaType')!r}, "
            f"expected {OCI_INDEX_MEDIA_TYPE!r}"
        )
    for platform, media_type in sorted(media_types.items()):
        if media_type != OCI_MANIFEST_MEDIA_TYPE:
            raise fail(
                f"the image of {platform} has media type {media_type!r}, "
                f"expected {OCI_MANIFEST_MEDIA_TYPE!r}"
            )
    if len(selected) != len(manifests):
        raise fail("the image index names a platform more than once")
    for platform in sorted(set(selected) | set(platform_digests)):
        if selected.get(platform) != platform_digests.get(platform):
            raise fail(
                f"the image index selects {selected.get(platform)} for {platform}, "
                f"expected {platform_digests.get(platform)}"
            )


def write_checksums(directory: Path) -> Path:
    filename = "SHA256SUMS"
    paths = sorted(
        path
        for path in directory.iterdir()
        if path.is_file() and not path.name.startswith(".") and path.name != filename
    )
    if not paths:
        raise fail(f"no release files found in {directory}")
    lines = [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
        for path in paths
    ]
    destination = directory / filename
    destination.write_text("\n".join(lines) + "\n")
    return destination


def platform_digests(values: list[str], *, pending: bool = False) -> dict[str, str]:
    """Map each ``PLATFORM=DIGEST`` value to one sha256 digest for each image platform.

    With ``pending``, each digest must be the literal ``pending`` instead: a
    dry run before publication has no image to name.
    """
    digests: dict[str, str] = {}
    for value in values:
        platform, separator, digest = value.partition("=")
        if not separator or platform not in IMAGE_PLATFORMS or platform in digests:
            raise fail(
                f"platform digest {value!r} must name one of {', '.join(IMAGE_PLATFORMS)} once"
            )
        if pending and digest != PENDING_DIGEST:
            raise fail(f"image digest {digest!r} of {platform} is not {PENDING_DIGEST!r}")
        if not pending and not DIGEST_PATTERN.fullmatch(digest):
            raise fail(f"image digest {digest!r} of {platform} is not a sha256 digest")
        digests[platform] = digest
    missing = [platform for platform in IMAGE_PLATFORMS if platform not in digests]
    if missing:
        raise fail(f"no image digest for platform {', '.join(missing)}")
    return digests


def platform_placeholder(platform: str) -> str:
    """Name the release-note placeholder of one platform digest."""
    return "IMAGE_DIGEST_" + platform.replace("/", "_").upper()


def add_platform_digest_arg(parser_: argparse.ArgumentParser) -> None:
    parser_.add_argument(
        "--platform-digest", action="append", required=True, metavar="PLATFORM=DIGEST",
        help="the image digest of one platform of the index; give one for each platform",
    )


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__)
    sub = command.add_subparsers(dest="command", required=True)

    def root_arg(parser_: argparse.ArgumentParser) -> None:
        parser_.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])

    project = sub.add_parser("project-version")
    root_arg(project)

    validate_tag_parser = sub.add_parser("validate-tag")
    root_arg(validate_tag_parser)
    validate_tag_parser.add_argument("--tag", required=True)

    stamp = sub.add_parser("stamp-python")
    root_arg(stamp)
    stamp.add_argument("--output-dir", type=Path, required=True)
    stamp.add_argument("--version", required=True)
    stamp.add_argument("--source-revision", required=True)

    installer = sub.add_parser("stamp-installer")
    root_arg(installer)
    installer.add_argument("--output", type=Path, required=True)
    installer.add_argument("--version", required=True)

    distributions = sub.add_parser("validate-distributions")
    root_arg(distributions)
    distributions.add_argument("--dist", type=Path, required=True)
    distributions.add_argument("--version", required=True)
    distributions.add_argument("--source-revision")

    native = sub.add_parser("make-native-archive")
    native.add_argument("--prefix", type=Path, required=True)
    native.add_argument("--output", type=Path, required=True)
    native.add_argument("--version", required=True)
    native.add_argument("--architecture", choices=NATIVE_ARCHITECTURES, required=True)

    native_check = sub.add_parser("validate-native-archive")
    native_check.add_argument("--archive", type=Path, required=True)
    native_check.add_argument("--version", required=True)
    native_check.add_argument("--architecture", choices=NATIVE_ARCHITECTURES, required=True)
    native_check.add_argument("--source-revision")

    runner = sub.add_parser("validate-runner")
    runner.add_argument("--runner", type=Path, required=True)
    runner.add_argument("--version", required=True)
    runner.add_argument("--source-revision")

    image = sub.add_parser("validate-image")
    image.add_argument("--image", required=True)
    image.add_argument("--version", required=True)
    image.add_argument("--source-revision")

    notes = sub.add_parser("render-notes")
    notes.add_argument("--template", type=Path, required=True)
    notes.add_argument("--output", type=Path, required=True)
    notes.add_argument("--version", required=True)
    notes.add_argument("--source-revision", required=True)
    notes.add_argument("--image-reference", required=True)
    notes.add_argument("--image-digest", required=True)
    add_platform_digest_arg(notes)
    notes.add_argument(
        "--digests-pending", action="store_true",
        help=f"each platform digest is {PENDING_DIGEST!r}: a dry run before publication",
    )

    title = sub.add_parser("validate-release-title")
    title.add_argument("--title", required=True)
    title.add_argument("--version", required=True)

    metadata = sub.add_parser("write-release-metadata")
    metadata.add_argument("--output", type=Path, required=True)
    metadata.add_argument("--version", required=True)
    metadata.add_argument("--source-revision", required=True)
    metadata.add_argument("--image-reference", required=True)
    metadata.add_argument("--image-digest", required=True)
    add_platform_digest_arg(metadata)
    metadata.add_argument("--bundle", type=Path, required=True,
                          help="directory with the native archives to list")

    index = sub.add_parser("validate-image-index")
    index.add_argument("--index", type=Path, required=True,
                       help="the raw OCI index, as `docker buildx imagetools inspect --raw` gives it")
    add_platform_digest_arg(index)

    checksums = sub.add_parser("checksums")
    checksums.add_argument("--directory", type=Path, required=True)

    return command


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "project-version":
            print(project_version(args.root))
        elif args.command == "validate-tag":
            version = tag_version(args.tag)
            if version != project_version(args.root):
                raise fail(f"tag version {version!r} does not match project version")
            print(version)
        elif args.command == "stamp-python":
            print(
                stamp_python(
                    args.root,
                    args.version,
                    args.source_revision,
                    args.output_dir,
                )
            )
        elif args.command == "stamp-installer":
            print(stamp_installer(args.root, args.version, args.output))
        elif args.command == "validate-distributions":
            for artifact in validate_distributions(
                args.root, args.dist, args.version, args.source_revision
            ):
                print(artifact)
        elif args.command == "make-native-archive":
            print(make_native_archive(
                args.prefix, args.output, args.version, args.architecture
            ))
        elif args.command == "validate-native-archive":
            validate_native_archive(
                args.archive, args.version, args.architecture, args.source_revision
            )
        elif args.command == "validate-runner":
            validate_runner(args.runner, args.version, args.source_revision)
        elif args.command == "validate-image":
            validate_image(args.image, args.version, args.source_revision)
        elif args.command == "render-notes":
            values = {
                "VERSION": args.version,
                "SOURCE_REVISION": args.source_revision,
                "IMAGE_REFERENCE": args.image_reference,
                "IMAGE_DIGEST": args.image_digest,
            }
            for platform, digest in platform_digests(
                args.platform_digest, pending=args.digests_pending
            ).items():
                values[platform_placeholder(platform)] = digest
            print(render_notes(args.template, args.output, values))
        elif args.command == "validate-release-title":
            validate_release_title(args.title, args.version)
        elif args.command == "write-release-metadata":
            print(
                write_release_metadata(
                    args.output,
                    args.version,
                    args.source_revision,
                    args.image_reference,
                    args.image_digest,
                    platform_digests(args.platform_digest),
                    args.bundle,
                )
            )
        elif args.command == "validate-image-index":
            validate_image_index(
                args.index.read_text(), platform_digests(args.platform_digest)
            )
        elif args.command == "checksums":
            print(write_checksums(args.directory))
        else:  # pragma: no cover - argparse enforces the command set
            raise fail(f"unknown command {args.command}")
    except (OSError, ReleaseError, tarfile.TarError, zipfile.BadZipFile) as exc:
        print(f"release: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
