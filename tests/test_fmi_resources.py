"""Resource-dependent external FMUs must work without an exporter rebuild."""
import hashlib
import json
import platform
import re
import struct
import zipfile
from pathlib import Path

import pytest
from sil.fmi.archive import Extraction
from sil.manifest import Manifest
from sil.participant import ManifestError

FIXTURES = Path(__file__).parent / "fixtures/pythonfmu3"
linux_fmu = pytest.mark.skipif(
    platform.system() != "Linux" or platform.machine() != "x86_64",
    reason="External fixture qualified on Linux x86-64",
)


@pytest.mark.parametrize("model", ["AccController", "AccPlant"])
def test_retained_external_archive_identity(model):
    identity = json.loads((FIXTURES / f"{model}.identity.json").read_text())
    assert hashlib.sha256((FIXTURES / f"{model}.fmu").read_bytes()).hexdigest() == identity["archive_sha256"]


def test_absent_resources_have_no_path(tmp_path):
    assert Extraction.resource_path(tmp_path) is None
    (tmp_path / "resources").mkdir()
    assert Extraction.resource_path(tmp_path) == tmp_path / "resources"


@pytest.fixture
def extraction(tmp_path):
    made = Extraction(tmp_path)
    yield made
    made.cleanup()


def _archive(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("modelDescription.xml", "<fmiModelDescription/>")
    return path


def test_an_instance_directory_that_already_exists_is_a_manifest_error(tmp_path, extraction):
    archive = _archive(tmp_path / "node.fmu")
    extraction.unpack(archive, "node")
    with pytest.raises(ManifestError, match="of instance 'node'"):
        extraction.unpack(archive, "node")


def test_an_instance_directory_that_cannot_be_made_is_a_manifest_error(tmp_path, extraction):
    archive = _archive(tmp_path / "node.fmu")
    with pytest.raises(ManifestError, match="of instance 'a/b'"):
        extraction.unpack(archive, "a/b")


@linux_fmu
@pytest.mark.parametrize("model,field,starts,wanted", [
    ("AccController", "accel_mps2", ["gap_m=43.5", "relative_speed_mps=0", "ego_speed_mps=25"],
     [0.35, 0.35]),
    ("AccPlant", "ego_position_m", ["accel_mps2=1.5"], [2.5075, 5.03]),
])
def test_importer_loads_external_resources_at_run_boundary(run_sil, tmp_path, model, field, starts, wanted):
    from sil.recording import read_records

    manifest = Manifest(duration_ns=200_000_000)
    manifest.add_schemas({"Output": {"fields": [{"name": field, "type": "f64"}]}})
    manifest.add_channel("out", schema="Output")
    command = ["python3", "-m", "sil.fmi", str((FIXTURES / f"{model}.fmu").resolve()),
               "--bind", f"out:{field}={field}"]
    for value in starts:
        command.extend(["--start", value])
    manifest.add_process("external", command=command, step_period_ns=100_000_000, publishes=["out"])
    path = tmp_path / "manifest.json"
    manifest.write(path)
    result = run_sil(path)
    assert result.returncode == 0, result.stderr
    records = list(read_records(result.mcap_path))
    assert [t for _, t, _ in records] == [0, 100_000_000]
    assert [struct.unpack("<d", data)[0] for _, _, data in records] == pytest.approx(wanted)


@linux_fmu
def test_group_wires_the_archives_resource_directory(monkeypatch, tmp_path):
    """Group lifecycle policy is separate; verify its constructor handoff too."""
    from sil.fmi import ModelDescription
    from sil.fmi import terminals
    import zipfile

    with zipfile.ZipFile(FIXTURES / "AccController.fmu") as archive:
        archive.extractall(tmp_path)
    received = []

    class LifecycleProbe:
        def __init__(self, binary, description, *, event_mode, resource_path):
            received.append(resource_path)

        def apply_start_values(self, starts):
            pass

        def initialize(self):
            pass

    monkeypatch.setattr(terminals, "CoSimulation", LifecycleProbe)
    instance = terminals.Instance("resource-handoff", ModelDescription.read(tmp_path))
    instance.instantiate(tmp_path, [])
    assert received == [tmp_path / "resources"]


def _patched(path: Path, method: int, *, offsets: tuple[int, int], value: int) -> Path:
    """An archive of one member whose header field at `offsets` (local,
    central) is `value`."""
    with zipfile.ZipFile(path, "w", compression=method) as archive:
        archive.writestr("modelDescription.xml", "<fmiModelDescription/>" * 64)
    data = bytearray(path.read_bytes())
    local, central = data.find(b"PK\x03\x04"), data.find(b"PK\x01\x02")
    struct.pack_into("<H", data, local + offsets[0], value)
    struct.pack_into("<H", data, central + offsets[1], value)
    path.write_bytes(bytes(data))
    return path


def _corrupt(path: Path) -> Path:
    """A deflated member whose compressed data is not a deflate stream."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("modelDescription.xml", "<fmiModelDescription/>" * 64)
    data = bytearray(path.read_bytes())
    start = data.find(b"PK\x03\x04") + 30 + len("modelDescription.xml")
    data[start] = 0xFF  # BTYPE 11: a reserved block type
    path.write_bytes(bytes(data))
    return path


@pytest.mark.parametrize("make", [
    # Compression method 99 (AES) is one the standard library cannot read.
    lambda path: _patched(path, zipfile.ZIP_STORED, offsets=(8, 10), value=99),
    # General purpose flag bit 0: the member is encrypted.
    lambda path: _patched(path, zipfile.ZIP_STORED, offsets=(6, 8), value=1),
    _corrupt,
], ids=["unsupported-compression", "encrypted", "corrupt-data"])
def test_an_unreadable_member_is_a_manifest_error(tmp_path, extraction, make):
    archive = make(tmp_path / "node.fmu")
    prefix = f"cannot read FMU '{archive}' of instance 'node': "
    with pytest.raises(ManifestError, match="^" + re.escape(prefix)):
        extraction.unpack(archive, "node")
