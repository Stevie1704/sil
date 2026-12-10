"""Run provenance side-cars at the runner boundary."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

from conftest import BUILD_DIR, ROOT
from test_fmi import fmu_manifest
from toys import add_thrower, toy_manifest


# A Process participant that completes the Step protocol and exits. Several
# tests only need a participant that runs to completion.
STEP_LOOP = (
    "#!/bin/sh\n"
    "printf '%s\\n' '{\"op\":\"ready\"}'\n"
    "while IFS= read -r line; do\n"
    "  case \"$line\" in\n"
    "    *'\"op\":\"step\"'* ) printf '%s\\n' '{\"op\":\"step_done\",\"out\":[]}' ;;\n"
    "    *'\"op\":\"shutdown\"'* ) exit 0 ;;\n"
    "  esac\n"
    "done\n"
)

# STEP_LOOP for a participant that runs with the Clock shim. Its interpreter is
# this Python, not /bin/sh: macOS inserts no library into a platform binary
# while SIP is on, and with SIP off (the GitHub macOS runner) dyld refuses the
# arm64 shim in the arm64e /bin/sh, so the participant aborts.
SHIMMED_STEP_LOOP = (
    f"#!{sys.executable}\n"
    "import sys\n"
    "print('{\"op\":\"ready\"}', flush=True)\n"
    "for line in sys.stdin:\n"
    "    if '\"op\":\"step\"' in line:\n"
    "        print('{\"op\":\"step_done\",\"out\":[]}', flush=True)\n"
    "    elif '\"op\":\"shutdown\"' in line:\n"
    "        break\n"
)


def sidecar(path: Path) -> dict:
    return json.loads(path.with_name(path.name + ".provenance.json").read_text())


def command_files(document: dict) -> dict:
    """Digest of every file a Participant command named, keyed by path."""
    return {
        entry["file"]["path"]: entry["file"]["sha256"]
        for entry in document["artifacts"]["command_files"]
        if entry["file"]
    }


def archive_digest(document: dict, archive: Path) -> str:
    return command_files(document)[str(archive.resolve())]


def native_manifest(library: Path):
    manifest = toy_manifest(duration_ns=10_000_000)
    manifest.add_channel("ticks", schema="toy.Counter")
    manifest.add_native(
        "producer",
        library=str(library),
        config={"channel": "ticks", "period_ns": 10_000_000},
        publishes=["ticks"],
    )
    return manifest


def test_successful_record_binds_runner_process_and_machine(
    run_sil, sil_run, tmp_path
):
    script = tmp_path / "participant.py"
    script.write_text(SHIMMED_STEP_LOOP)
    script.chmod(0o755)

    manifest = toy_manifest(duration_ns=1)
    manifest.add_process(
        "process", command=[str(script)], step_period_ns=1, shim=True
    )
    ref = manifest.write(tmp_path / "manifest.json")
    out = tmp_path / "out.mcap"

    proc = run_sil(ref.path, out=out)
    assert proc.returncode == 0, proc.stderr

    document = sidecar(out)
    assert document["schema_version"] == 2
    assert document["manifest_hash"] == ref.hash
    assert document["run_exit_code"] == 0
    assert document["recording"]["sha256"] == hashlib.sha256(
        out.read_bytes()
    ).hexdigest()
    assert document["machine_class"]["id"] == "/".join(
        [
            document["machine_class"]["os"],
            document["machine_class"]["architecture"],
            document["machine_class"]["libc"],
        ]
    )

    runner = document["artifacts"]["runner"]
    assert runner["path"] == str(Path(sil_run).resolve())
    assert runner["sha256"] == hashlib.sha256(Path(runner["path"]).read_bytes()).hexdigest()

    [process] = document["artifacts"]["process_participants"]
    assert process["name"] == "process"
    assert process["command"][0] == str(script.resolve())
    assert process["executable"]["path"] == str(script.resolve())
    assert process["executable"]["sha256"] == hashlib.sha256(
        script.read_bytes()
    ).hexdigest()
    clock_shim = document["artifacts"]["clock_shim"]
    assert clock_shim["sha256"] == hashlib.sha256(
        Path(clock_shim["path"]).read_bytes()
    ).hexdigest()


def test_provenance_is_byte_deterministic_and_has_no_recording_path(
    run_sil, tmp_path
):
    script = tmp_path / "participant.sh"
    script.write_text(STEP_LOOP)
    script.chmod(0o755)
    manifest = toy_manifest(duration_ns=1)
    manifest.add_process("process", command=[str(script)], step_period_ns=1)
    ref = manifest.write(tmp_path / "manifest.json")

    first = tmp_path / "first.mcap"
    second = tmp_path / "second.mcap"
    assert run_sil(ref.path, out=first).returncode == 0
    assert run_sil(ref.path, out=second).returncode == 0
    assert first.with_name(first.name + ".provenance.json").read_bytes() == (
        second.with_name(second.name + ".provenance.json").read_bytes()
    )
    assert "first.mcap" not in first.with_name(
        first.name + ".provenance.json"
    ).read_text()


def test_participant_entries_are_sorted_by_name(run_sil, tmp_path):
    script = tmp_path / "participant.sh"
    script.write_text(STEP_LOOP)
    script.chmod(0o755)
    manifest = toy_manifest(duration_ns=1)
    manifest.add_process("zulu", command=[str(script)], step_period_ns=1)
    manifest.add_process("alpha", command=[str(script)], step_period_ns=1)
    ref = manifest.write(tmp_path / "manifest.json")
    out = tmp_path / "out.mcap"

    proc = run_sil(ref.path, out=out)
    assert proc.returncode == 0, proc.stderr
    document = sidecar(out)
    assert [participant["name"] for participant in document["artifacts"][
        "process_participants"
    ]] == ["alpha", "zulu"]


def test_replacing_native_bytes_changes_only_provenance_identity(
    run_sil, tmp_path
):
    library = tmp_path / "producer.silp"
    shutil.copy2(BUILD_DIR / "toy_producer.silp", library)
    manifest = native_manifest(library)
    ref = manifest.write(tmp_path / "manifest.json")

    first = tmp_path / "first.mcap"
    assert run_sil(ref.path, out=first).returncode == 0
    first_record = sidecar(first)

    library.write_bytes(library.read_bytes() + b"\nprovenance variant\n")
    second = tmp_path / "second.mcap"
    second_proc = run_sil(ref.path, out=second)
    assert second_proc.returncode == 0, second_proc.stderr
    second_record = sidecar(second)

    assert ref.hash == manifest.hash()
    first_library = first_record["artifacts"]["native_participants"][0]["library"]
    second_library = second_record["artifacts"]["native_participants"][0]["library"]
    assert first_library["path"] == second_library["path"] == str(library.resolve())
    assert first_library["sha256"] != second_library["sha256"]


def test_replacing_process_executable_bytes_changes_provenance(
    run_sil, tmp_path
):
    script = tmp_path / "participant.sh"
    script.write_text(STEP_LOOP)
    script.chmod(0o755)
    manifest = toy_manifest(duration_ns=1)
    manifest.add_process("process", command=[str(script)], step_period_ns=1)
    ref = manifest.write(tmp_path / "manifest.json")

    first = tmp_path / "first.mcap"
    assert run_sil(ref.path, out=first).returncode == 0
    first_digest = sidecar(first)["artifacts"]["process_participants"][0][
        "executable"
    ]["sha256"]

    script.write_bytes(script.read_bytes() + b"\n# changed bytes\n")
    second = tmp_path / "second.mcap"
    proc = run_sil(ref.path, out=second)
    assert proc.returncode == 0, proc.stderr
    second_digest = sidecar(second)["artifacts"]["process_participants"][0][
        "executable"
    ]["sha256"]
    assert ref.hash == manifest.hash()
    assert first_digest != second_digest


def test_replacing_fmu_bytes_changes_provenance(
    run_sil, tmp_path
):
    fmu = tmp_path / "model.fmu"
    shutil.copy2(ROOT / "tests/fixtures/reference-fmus/3.0/Feedthrough.fmu", fmu)
    manifest = fmu_manifest(fmu=fmu)
    ref = manifest.write(tmp_path / "manifest.json")

    first = tmp_path / "first.mcap"
    assert run_sil(ref.path, out=first).returncode == 0
    first_digest = archive_digest(sidecar(first), fmu)

    fmu.write_bytes(fmu.read_bytes() + b"provenance variant")
    second = tmp_path / "second.mcap"
    proc = run_sil(ref.path, out=second)
    assert proc.returncode == 0, proc.stderr
    second_digest = archive_digest(sidecar(second), fmu)
    assert ref.hash == manifest.hash()
    assert first_digest != second_digest


def test_failed_run_keeps_resolved_artifacts_in_sidecar(run_sil, tmp_path):
    manifest = toy_manifest(duration_ns=10_000_000)
    add_thrower(manifest, throw_in="task", kind="std", period_ns=10_000_000)
    ref = manifest.write(tmp_path / "manifest.json")
    out = tmp_path / "failed.mcap"

    proc = run_sil(ref.path, out=out)
    assert proc.returncode == 1
    document = sidecar(out)
    assert document["run_exit_code"] == 1
    assert document["manifest_hash"] == ref.hash
    assert document["artifacts"]["native_participants"][0]["library"][
        "sha256"
    ]


def test_no_recording_still_emits_a_sidecar(run_sil, sil_run, tmp_path):
    manifest = toy_manifest(duration_ns=1)
    path = manifest.write(tmp_path / "manifest.json").path
    proc = subprocess.run(
        [str(sil_run), str(path), "--no-recording"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "out.mcap").exists()
    document = json.loads(
        (tmp_path / "out.mcap.provenance.json").read_text()
    )
    assert document["recording"]["digest_state"] == "not_requested"
    assert document["run_exit_code"] == 0


def test_unreadable_artifact_is_exit_two_and_explained_in_sidecar(
    run_sil, tmp_path
):
    manifest = toy_manifest(duration_ns=1)
    manifest.add_process(
        "missing",
        command=[str(tmp_path / "does-not-exist")],
        step_period_ns=1,
    )
    ref = manifest.write(tmp_path / "manifest.json")
    out = tmp_path / "missing.mcap"

    proc = run_sil(ref.path, out=out)
    assert proc.returncode == 2
    assert "does-not-exist" in proc.stderr
    document = sidecar(out)
    assert document["run_exit_code"] == 2
    assert any("Process participant 'missing'" in error["artifact"]
               for error in document["errors"])


def test_record_is_byte_identical_from_any_working_directory(
    sil_run, tmp_path
):
    """Manifest-named artifacts anchor to the Manifest, not to the caller's cwd.

    Two Runs of one Manifest launched from two different directories describe
    the same artifacts, so their records have to be the same bytes.
    """
    script = tmp_path / "participant.sh"
    script.write_text(STEP_LOOP)
    script.chmod(0o755)
    manifest = toy_manifest(duration_ns=1)
    manifest.add_process("process", command=[str(script)], step_period_ns=1)
    ref = manifest.write(tmp_path / "manifest.json")

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    records = []
    for index, directory in enumerate((tmp_path, elsewhere)):
        out = tmp_path / f"run{index}.mcap"
        proc = subprocess.run(
            [str(sil_run), str(ref.path), "-o", str(out)],
            cwd=directory,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        records.append(out.with_name(out.name + ".provenance.json").read_bytes())

    assert records[0] == records[1]


def test_command_files_are_digested_without_knowing_the_standard(
    run_sil, tmp_path
):
    """The kernel digests files a command names; it does not parse the command.

    An argument that names no file is not an artifact, so an unrecognised flag
    can never turn a working Run into a Manifest error.
    """
    payload = tmp_path / "scenario.xosc"
    payload.write_text("<OpenSCENARIO/>\n")
    script = tmp_path / "participant.sh"
    script.write_text(STEP_LOOP)
    script.chmod(0o755)

    manifest = toy_manifest(duration_ns=1)
    manifest.add_process(
        "consumer",
        command=[str(script), "--verbose", str(payload), "ticks"],
        step_period_ns=1,
    )
    ref = manifest.write(tmp_path / "manifest.json")
    out = tmp_path / "out.mcap"

    proc = run_sil(ref.path, out=out)
    assert proc.returncode == 0, proc.stderr

    files = command_files(sidecar(out))
    assert files == {
        str(payload.resolve()): hashlib.sha256(payload.read_bytes()).hexdigest()
    }


# A Process participant that writes its second argument into the directory the
# first one names, then completes the Step protocol.
RECORD_SECOND_ARGUMENT = (
    "#!/bin/sh\n"
    "printf '%s\\n' \"$2\" > \"$1/argument\"\n"
)


def write_recording_participant(directory: Path) -> Path:
    script = directory / "participant.sh"
    script.write_text(RECORD_SECOND_ARGUMENT + STEP_LOOP)
    script.chmod(0o755)
    return script


def test_a_bare_argument_is_a_literal_even_beside_a_file_of_its_name(
    run_sil, tmp_path
):
    """A bare word is never a path, so a file of its name cannot change it.

    The participant receives the word as written. The side-car keeps the word
    and digests no file for it, although a file of that name sits beside the
    Manifest.
    """
    (tmp_path / "counter").write_text("beside the Manifest\n")
    received = tmp_path / "received"
    received.mkdir()
    script = write_recording_participant(tmp_path)

    manifest = toy_manifest(duration_ns=1)
    manifest.add_process(
        "consumer",
        command=[str(script), str(received), "counter"],
        step_period_ns=1,
    )
    ref = manifest.write(tmp_path / "manifest.json")
    out = tmp_path / "out.mcap"

    proc = run_sil(ref.path, out=out)
    assert proc.returncode == 0, proc.stderr

    assert (received / "argument").read_text() == "counter\n"
    document = sidecar(out)
    assert document["artifacts"]["process_participants"][0]["command"] == [
        str(script), str(received), "counter"
    ]
    assert command_files(document) == {}


def test_a_path_argument_with_a_slash_resolves_beside_the_manifest(
    run_sil, tmp_path
):
    """A `./` path names the Manifest's file, so it is rewritten and digested."""
    payload = tmp_path / "counter"
    payload.write_text("beside the Manifest\n")
    received = tmp_path / "received"
    received.mkdir()
    script = write_recording_participant(tmp_path)

    manifest = toy_manifest(duration_ns=1)
    manifest.add_process(
        "consumer",
        command=[str(script), str(received), "./counter"],
        step_period_ns=1,
    )
    ref = manifest.write(tmp_path / "manifest.json")
    out = tmp_path / "out.mcap"

    proc = run_sil(ref.path, out=out)
    assert proc.returncode == 0, proc.stderr

    assert (received / "argument").read_text() == f"{payload}\n"
    assert command_files(sidecar(out)) == {
        str(payload.resolve()): hashlib.sha256(payload.read_bytes()).hexdigest()
    }
