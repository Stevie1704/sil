"""Offline regression bundles at the `sil bundle` boundary (issue #200).

Every bundle here is prepared from the source tree and then sealed, verified
and run by the staged installation: the wheel in its own venv and the CMake
install prefix. The declared environment names only those two directories,
so no source checkout, compiler, exporter or independent importer is
reachable from a Run.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import ROOT, load_module

prepare = load_module("bundle_prepare", ROOT / "examples" / "bundle" / "prepare.py")


@pytest.fixture(scope="module")
def runtime(installed_python: Path, staged_prefix: Path):
    return prepare.Runtime(installed_python / "bin", staged_prefix / "bin")


@pytest.fixture(scope="module")
def library_binary(build_dir: Path) -> Path:
    path = build_dir / "speed_filter.so"
    assert path.is_file(), f"library build missing at {path}"
    return path


def sil_bundle(runtime, *args) -> subprocess.CompletedProcess:
    """The installed command, with no source tree on any path."""
    env = {"PATH": f"{runtime.python_bin}:{runtime.sil_bin}", "PYTHONNOUSERSITE": "1"}
    return subprocess.run([str(runtime.python_bin / "sil"), "bundle", *map(str, args)],
                          env=env, capture_output=True, text=True)


def sealed(runtime, root: Path) -> Path:
    proc = sil_bundle(runtime, "seal", root)
    assert proc.returncode == 0, proc.stderr
    return root


def summary(evidence: Path) -> dict:
    return json.loads((evidence / "summary.json").read_text())


def digests(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def library_bundle(tmp_path, runtime, library_binary) -> Path:
    prepare.library(tmp_path / "library", runtime, library_binary)
    return sealed(runtime, tmp_path / "library")


def test_library_bundle_runs_offline_and_keeps_its_inputs(
        library_bundle, runtime, tmp_path):
    before = digests(library_bundle)
    evidence = tmp_path / "evidence"

    proc = sil_bundle(runtime, "run", library_bundle, "-o", evidence)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = summary(evidence)
    assert result["verdict"] == "pass"
    assert result["bundle_unchanged"] is True
    lock = json.loads((library_bundle / "bundle.lock.json").read_text())
    assert result["runtime"] == lock["dependencies"]["runner"]["build_info"]
    assert result["bundle"] == "library"
    assert "does not close" in result["dependency_closure"]
    (run,) = result["runs"]
    assert run["exit_code"] == 0
    assert run["determinism"]["verdict"] == "pass"
    runs = evidence / "runs" / "library"
    for name in ("run-1.mcap", "run-2.mcap", "run-1.provenance.json", "run-1.log"):
        assert (runs / name).is_file()
    provenance = json.loads((runs / "run-1.provenance.json").read_text())
    assert provenance["manifest_hash"] == run["manifest_sha256"]
    assert digests(library_bundle) == before
    assert str(ROOT) not in json.dumps(result)


def test_seal_records_the_dependencies_a_manifest_hash_does_not_cover(
        library_bundle, runtime):
    lock = json.loads((library_bundle / "bundle.lock.json").read_text())

    python = lock["dependencies"]["python"]
    assert set(python["modules"]) == set(prepare.MODULES)
    assert python["modules"]["sil"]["sha256"]
    assert str(ROOT) not in json.dumps(python["modules"]["sil"]["origin"])
    assert lock["dependencies"]["runner"]["build_info"]["version"]
    assert set(lock["contents_sha256"]) >= {
        "bundle.json", "library.json", "speed_filter.so", "adapter.py",
        "binding.py", "signals.csv", "signals.mcap"}


def test_fmu_replay_bundle_passes_its_prepared_reference(
        tmp_path, runtime, build_dir):
    root = prepare.fmu_replay(tmp_path / "fmu", runtime,
                              build_dir / "EgoMotion.so").parent
    sealed(runtime, root)

    proc = sil_bundle(runtime, "run", root, "-o", tmp_path / "evidence")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    (run,) = summary(tmp_path / "evidence")["runs"]
    assert run["comparisons"]["reference"] == {
        "verdict": "pass", "divergences": 0, "coverage_problems": 0}
    report = tmp_path / "evidence" / "runs" / "fmu-replay" / "reference.comparison.json"
    assert json.loads(report.read_text())["verdict"] == "pass"


def test_coupled_bundle_runs_the_loop_and_its_replacement(
        tmp_path, runtime, build_dir, sil_run):
    fmu = ROOT / "tests" / "fixtures" / "reference-fmus" / "3.0" / "Feedthrough.fmu"
    root = prepare.coupling(tmp_path / "coupling", runtime, fmu, sil_run).parent
    sealed(runtime, root)

    proc = sil_bundle(runtime, "run", root, "-o", tmp_path / "evidence")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    runs = {r["name"]: r for r in summary(tmp_path / "evidence")["runs"]}
    assert set(runs) == {"coupled", "substituted"}
    for run in runs.values():
        assert run["determinism"]["verdict"] == "pass"
        assert run["comparisons"]["retained"]["verdict"] == "pass"


def test_a_tampered_artifact_refuses_the_bundle_before_any_run(
        library_bundle, runtime, tmp_path):
    csv = library_bundle / "signals.csv"
    csv.write_text(csv.read_text().replace("8", "9", 1))

    proc = sil_bundle(runtime, "run", library_bundle, "-o", tmp_path / "evidence")

    assert proc.returncode == 2
    assert "altered artifact signals.csv" in proc.stderr
    result = summary(tmp_path / "evidence")
    assert result["verdict"] == "refused"
    assert result["runs"] == []
    assert not (tmp_path / "evidence" / "runs").exists()


def test_a_resealed_bundle_is_refused_against_the_kept_lock_digest(
        tmp_path, runtime, library_binary):
    root = tmp_path / "library"
    prepare.library(root, runtime, library_binary)
    proc = sil_bundle(runtime, "seal", root)
    kept = proc.stdout.split("lock sha256 ")[1].strip()
    assert sil_bundle(runtime, "verify", root, "--expect-lock", kept).returncode == 0
    csv = root / "signals.csv"
    csv.write_text(csv.read_text().replace("8", "9", 1))
    (root / "bundle.lock.json").unlink()
    sealed(runtime, root)

    proc = sil_bundle(runtime, "run", root, "--expect-lock", kept,
                      "-o", tmp_path / "evidence")

    assert proc.returncode == 2
    assert f"not the expected {kept}" in proc.stderr
    assert summary(tmp_path / "evidence")["verdict"] == "refused"


def test_a_malformed_lock_refuses_the_bundle(library_bundle, runtime):
    (library_bundle / "bundle.lock.json").write_text('{"sil_bundle_lock": 1}')

    proc = sil_bundle(runtime, "verify", library_bundle)

    assert proc.returncode == 2
    assert "is not a sil_bundle_lock 1" in proc.stderr


def test_a_lock_that_repeats_a_key_refuses_the_bundle(library_bundle, runtime):
    # The kept value would hide what the seal wrote first.
    lock_path = library_bundle / "bundle.lock.json"
    lock_path.write_text(lock_path.read_text().replace(
        "{", '{"root": "/elsewhere", ', 1))

    proc = sil_bundle(runtime, "verify", library_bundle)

    assert proc.returncode == 2
    assert "bundle.lock.json: object '' repeats key 'root'" in proc.stderr


def test_an_unsealed_file_in_the_bundle_refuses_it(library_bundle, runtime):
    (library_bundle / "extra.py").write_text("")

    proc = sil_bundle(runtime, "verify", library_bundle)

    assert proc.returncode == 2
    assert "unsealed file extra.py" in proc.stderr


def test_a_missing_dependency_refuses_the_bundle(
        tmp_path, runtime, library_binary):
    vendor = tmp_path / "vendor" / "speed_filter.so"
    vendor.parent.mkdir()
    shutil.copyfile(library_binary, vendor)
    root = prepare.library(tmp_path / "library", runtime, vendor, bundled=False).parent
    sealed(runtime, root)
    vendor.unlink()

    proc = sil_bundle(runtime, "run", root, "-o", tmp_path / "evidence")

    assert proc.returncode == 2
    assert f"missing dependency: file {vendor.resolve()}" in proc.stderr


def test_a_changed_dependency_refuses_the_bundle(tmp_path, runtime, library_binary):
    vendor = tmp_path / "vendor" / "speed_filter.so"
    vendor.parent.mkdir()
    shutil.copyfile(library_binary, vendor)
    root = prepare.library(tmp_path / "library", runtime, vendor, bundled=False).parent
    sealed(runtime, root)
    with vendor.open("ab") as f:
        f.write(b"\0")

    proc = sil_bundle(runtime, "verify", root)

    assert proc.returncode == 2
    assert f"file {vendor.resolve()} differs from its seal" in proc.stderr


def test_a_reference_mismatch_fails_the_comparison(tmp_path, runtime, build_dir):
    # A reference prepared wrongly: 0.1 m/s too fast at 0.5 s.
    source = (ROOT / "examples" / "fmu-replay" / "reference.csv").read_text()
    wrong = tmp_path / "reference.csv"
    wrong.write_text(source.replace("0.5,20.45,", "0.5,20.55,"))
    assert wrong.read_text() != source
    root = prepare.fmu_replay(tmp_path / "fmu", runtime, build_dir / "EgoMotion.so",
                              reference_csv=wrong).parent
    sealed(runtime, root)

    proc = sil_bundle(runtime, "run", root, "-o", tmp_path / "evidence")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = summary(tmp_path / "evidence")
    assert result["verdict"] == "fail"
    (run,) = result["runs"]
    assert run["exit_code"] == 0
    assert run["determinism"]["verdict"] == "pass"
    assert run["comparisons"]["reference"]["verdict"] == "fail"


def test_a_behavioral_failure_fails_the_run(tmp_path, runtime, build_dir):
    root = prepare.library(tmp_path / "library", runtime,
                           build_dir / "speed_filter_defect.so").parent
    sealed(runtime, root)

    proc = sil_bundle(runtime, "run", root, "-o", tmp_path / "evidence")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    (run,) = summary(tmp_path / "evidence")["runs"]
    assert run["verdict"] == "fail"
    assert run["exit_code"] == 1
    assert run["determinism"] is None
    assert (tmp_path / "evidence" / "runs" / "library" / "run-1.log").read_text()


def test_a_moved_bundle_is_refused(library_bundle, runtime, tmp_path):
    moved = tmp_path / "moved"
    shutil.copytree(library_bundle, moved)

    proc = sil_bundle(runtime, "verify", moved)

    assert proc.returncode == 2
    assert "sealed at" in proc.stderr


def test_a_reachable_compiler_refuses_the_seal(tmp_path, runtime, library_binary):
    tools = tmp_path / "tools"
    tools.mkdir()
    compiler = tools / "cc"
    compiler.write_text("#!/bin/sh\n")
    compiler.chmod(0o755)
    root = tmp_path / "library"
    declaration = prepare.library(root, runtime, library_binary)
    document = json.loads(declaration.read_text())
    document["runtime"]["environment"]["PATH"] += f":{tools}"
    declaration.write_text(json.dumps(document))

    proc = sil_bundle(runtime, "seal", root)

    assert proc.returncode == 2
    assert f"excluded and present: executable cc at {compiler.resolve()}" in proc.stderr
    assert not (root / "bundle.lock.json").exists()


def test_seal_refuses_an_undeclared_file_and_an_undeclared_path(
        tmp_path, runtime, library_binary):
    root = tmp_path / "library"
    declaration = prepare.library(root, runtime, library_binary)
    document = json.loads(declaration.read_text())
    del document["artifacts"]["binding.py"]
    declaration.write_text(json.dumps(document))
    assert "file binding.py is in the bundle but not declared" in \
        sil_bundle(runtime, "seal", root).stderr

    outside = tmp_path / "outside"
    manifest = prepare.library(outside, runtime, library_binary, bundled=False)
    document = json.loads(manifest.read_text())
    document["dependencies"]["files"] = []
    manifest.write_text(json.dumps(document))
    proc = sil_bundle(runtime, "seal", outside)
    assert proc.returncode == 2
    assert f"library.json names {library_binary.resolve()}" in proc.stderr


def library_naming(tmp_path, runtime, library_binary, replaced: str, text: str) -> Path:
    """A library bundle whose Manifest names `text` where it named the
    bundle file `replaced`."""
    root = tmp_path / "library"
    prepare.library(root, runtime, library_binary)
    manifest = root / "library.json"
    before = manifest.read_text()
    old = json.dumps(str(root.resolve() / replaced))
    assert old in before
    manifest.write_text(before.replace(old, json.dumps(text)))
    return root


@pytest.mark.parametrize("text", [
    "../shared/libfoo.so",
    # The kernel opens the library at the lexically normal path, so the
    # missing directory does not stop the escape.
    "missing/../../shared/libfoo.so",
])
def test_seal_refuses_a_relative_library_path_that_leaves_the_bundle(
        tmp_path, runtime, library_binary, text):
    (tmp_path / "shared").mkdir()
    shutil.copyfile(library_binary, tmp_path / "shared" / "libfoo.so")
    root = library_naming(tmp_path, runtime, library_binary,
                          "speed_filter.so", text)

    proc = sil_bundle(runtime, "seal", root)

    assert proc.returncode == 2, proc.stderr
    assert f"library.json names {text}, which resolves outside the bundle" \
        in proc.stderr
    assert not (root / "bundle.lock.json").exists()


def test_seal_refuses_a_library_key_that_leaves_the_bundle(
        tmp_path, runtime, library_binary):
    # The Manifest of the #423 acceptance, written by hand. Seal reads every
    # string of the Manifest, so the key need not be one the kernel knows.
    (tmp_path / "shared").mkdir()
    shutil.copyfile(library_binary, tmp_path / "shared" / "libfoo.so")
    root = tmp_path / "library"
    prepare.library(root, runtime, library_binary)
    manifest = root / "library.json"
    manifest.write_text(manifest.read_text().replace(
        "{", '{"library": "../shared/libfoo.so", ', 1))

    proc = sil_bundle(runtime, "seal", root)

    assert proc.returncode == 2, proc.stderr
    assert "library.json names ../shared/libfoo.so, which resolves outside the bundle" \
        in proc.stderr
    assert not (root / "bundle.lock.json").exists()


@pytest.mark.parametrize("text", ["lib/libfoo.so", "sub/../lib/libfoo.so"])
def test_seal_accepts_a_relative_library_path_inside_the_bundle(
        tmp_path, runtime, library_binary, text):
    root = library_naming(tmp_path, runtime, library_binary, "speed_filter.so", text)
    (root / "lib").mkdir()
    (root / "sub").mkdir()
    shutil.copyfile(library_binary, root / "lib" / "libfoo.so")
    declaration = root / "bundle.json"
    document = json.loads(declaration.read_text())
    document["artifacts"]["lib/libfoo.so"] = "target"
    declaration.write_text(json.dumps(document))

    sealed(runtime, root)


def test_seal_refuses_a_relative_command_argument_that_leaves_the_bundle(
        tmp_path, runtime, library_binary):
    (tmp_path / "tool.py").write_text("")
    root = library_naming(tmp_path, runtime, library_binary, "adapter.py", "../tool.py")

    proc = sil_bundle(runtime, "seal", root)

    assert proc.returncode == 2, proc.stderr
    assert "library.json names ../tool.py, which resolves outside the bundle" \
        in proc.stderr


def test_seal_accepts_a_relative_path_to_a_declared_file(
        tmp_path, runtime, library_binary):
    (tmp_path / "shared").mkdir()
    shared = tmp_path / "shared" / "libfoo.so"
    shutil.copyfile(library_binary, shared)
    root = library_naming(tmp_path, runtime, library_binary,
                          "speed_filter.so", "../shared/libfoo.so")
    declaration = root / "bundle.json"
    document = json.loads(declaration.read_text())
    document["dependencies"]["files"].append(str(shared.resolve()))
    declaration.write_text(json.dumps(document))

    sealed(runtime, root)


def test_seal_ignores_a_relative_path_that_names_no_file(
        tmp_path, runtime, library_binary):
    root = library_naming(tmp_path, runtime, library_binary,
                          "speed_filter.so", "../shared/libfoo.so")

    sealed(runtime, root)


def test_seal_refuses_a_manifest_that_repeats_a_key(
        tmp_path, runtime, library_binary):
    # A path in a dropped first definition would not be checked.
    root = tmp_path / "library"
    prepare.library(root, runtime, library_binary)
    manifest = root / "library.json"
    manifest.write_text(manifest.read_text().replace(
        "{", '{"epoch_ns": 0, "epoch_ns": 0, ', 1))

    proc = sil_bundle(runtime, "seal", root)

    assert proc.returncode == 2, proc.stderr
    assert "Manifest library.json: object '' repeats key 'epoch_ns'" in \
        proc.stderr
    assert not (root / "bundle.lock.json").exists()


REPEATS = {
    "top level": ("{", '{"runs": [], ', "object '' repeats key 'runs'"),
    "inside a Run": ('"manifest": "library.json"',
                     '"manifest": "library.json", "manifest": "library.json"',
                     "object '/runs/0' repeats key 'manifest'"),
}


def repeat_a_declaration_key(root: Path, where: str) -> str:
    """Write a repeated key into the declaration; the expected message."""
    old, new, message = REPEATS[where]
    declaration = root / "bundle.json"
    declaration.write_text(declaration.read_text().replace(old, new, 1))
    return f"bundle.json: {message}"


@pytest.mark.parametrize("where", sorted(REPEATS))
def test_seal_refuses_a_declaration_that_repeats_a_key(
        tmp_path, runtime, library_binary, where):
    # The kept value would hide what the author wrote first.
    root = tmp_path / "library"
    prepare.library(root, runtime, library_binary)
    message = repeat_a_declaration_key(root, where)

    proc = sil_bundle(runtime, "seal", root)

    assert proc.returncode == 2, proc.stderr
    assert message in proc.stderr
    assert not (root / "bundle.lock.json").exists()


@pytest.mark.parametrize("literal, shared", [
    ("NaN", "invalid literal 'NaN'"),
    ("1e999", "number overflow parsing '1e999'")])
def test_seal_refuses_a_declaration_with_a_non_finite_number(
        tmp_path, runtime, library_binary, literal, shared):
    root = tmp_path / "library"
    prepare.library(root, runtime, library_binary)
    declaration = root / "bundle.json"
    declaration.write_text(declaration.read_text().replace(
        "{", f'{{"x": {literal}, ', 1))

    proc = sil_bundle(runtime, "seal", root)

    assert proc.returncode == 2, proc.stderr
    assert f"bundle.json: {shared} at '/x'" in proc.stderr
    assert not (root / "bundle.lock.json").exists()


@pytest.mark.parametrize("where", sorted(REPEATS))
def test_verify_refuses_a_sealed_declaration_that_repeats_a_key(
        library_bundle, runtime, where):
    # As a bundle that a release which accepted the repeat sealed.
    message = repeat_a_declaration_key(library_bundle, where)
    lock_path = library_bundle / "bundle.lock.json"
    lock = json.loads(lock_path.read_text())
    lock["contents_sha256"]["bundle.json"] = hashlib.sha256(
        (library_bundle / "bundle.json").read_bytes()).hexdigest()
    lock_path.write_text(json.dumps(lock))

    proc = sil_bundle(runtime, "verify", library_bundle)

    assert proc.returncode == 2, proc.stderr
    assert message in proc.stderr


def test_a_sealed_bundle_cannot_be_sealed_again(library_bundle, runtime):
    proc = sil_bundle(runtime, "seal", library_bundle)

    assert proc.returncode == 2
    assert "already sealed" in proc.stderr


@pytest.mark.parametrize("inside", [True, False])
def test_evidence_must_be_a_new_directory_outside_the_bundle(
        library_bundle, runtime, tmp_path, inside):
    if inside:
        evidence = library_bundle / "evidence"
    else:
        evidence = tmp_path / "used"
        evidence.mkdir()
        (evidence / "old.json").write_text("{}")

    proc = sil_bundle(runtime, "run", library_bundle, "-o", evidence)

    assert proc.returncode == 2
    assert "evidence directory" in proc.stderr
    assert not (library_bundle / "evidence").exists()
