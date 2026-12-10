"""Lifetime of the shared regions the kernel maps for a process participant.

Arenas and clock regions are temp files the kernel creates before it forks, so
the child can map them by path. Nothing may survive the run — not after a clean
run, not after a run that fails halfway through mapping them, and not after a
run that fails once the participants are already live.
"""

import contextlib
import errno
import os
import subprocess
import sys

import pytest

from sil.manifest import Manifest, SubscriberRoute

from conftest import COMPAT_ROUTE_CAPACITY, ROOT
from test_run_boundary import ARRAY_SCHEMAS

# A single field far larger than any address space: its arena passes manifest
# validation and fails at ftruncate or mmap, whichever the platform rejects
# first.
UNMAPPABLE_SCHEMAS = {
    "big.Unmappable": {
        "fields": [{"name": "bulk", "type": "u64", "count": 576_460_752_303_423_488}]
    }
}


def participant(script):
    return [sys.executable, str(ROOT / "tests" / "participants" / script)]


@pytest.fixture
def regions(tmp_path):
    """An empty directory the kernel's temp files are confined to."""
    path = tmp_path / "regions"
    path.mkdir()
    return path


def scoped_to(regions):
    """The environment that puts every region file in `regions`."""
    return {**os.environ, "TMPDIR": str(regions)}


def leftovers(regions):
    return sorted(
        p.name for p in regions.iterdir()
        if p.name.startswith(("sil_arena_", "sil_clock_"))
    )


class TestRegionLifetime:
    """Every mapped region unlinks its file, on success and on failure."""

    def _manifest(self, sink="array_echo.py", extra_channel=None):
        """A shimmed sink reading an arena-backed channel, so a run maps both
        region kinds. `extra_channel` appends a second subscribed arena."""
        m = Manifest(duration_ns=30_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("payload", schema="big.Payload", transport="shm")
        m.add_channel("mirror", schema="big.Payload")
        subscribes = [
            SubscriberRoute("payload", capacity=COMPAT_ROUTE_CAPACITY)
        ]
        if extra_channel:
            m.add_schemas(UNMAPPABLE_SCHEMAS)
            m.add_channel(extra_channel, schema="big.Unmappable", transport="shm")
            subscribes.append(
                SubscriberRoute(extra_channel, capacity=COMPAT_ROUTE_CAPACITY)
            )
        m.add_process(
            "source",
            command=participant("array_source.py"),
            step_period_ns=10_000_000,
            publishes=["payload"],
        )
        m.add_process(
            "sink",
            command=participant(sink),
            step_period_ns=10_000_000,
            subscribes=subscribes,
            publishes=["mirror"],
            shim=True,
        )
        return m

    def test_clean_run_leaves_no_region_files(self, run_sil, tmp_path, regions):
        manifest = self._manifest().write(tmp_path / "m.json").path
        proc = run_sil(manifest, env=scoped_to(regions))
        assert proc.returncode == 0, proc.stderr
        assert leftovers(regions) == []

    def test_failure_mapping_the_second_arena_releases_the_first(
        self, run_sil, tmp_path, regions
    ):
        # The sink maps "payload" first and fails on the second arena. The run
        # must report the Manifest error and still leave neither the first arena
        # nor the clock region behind.
        manifest = (
            self._manifest(extra_channel="oversized").write(tmp_path / "m.json").path
        )
        proc = run_sil(manifest, env=scoped_to(regions))
        assert proc.returncode == 2, proc.stderr
        assert "participant 'sink' channel 'oversized': arena" in proc.stderr
        assert leftovers(regions) == []

    def test_failure_mid_run_leaves_no_region_files(self, run_sil, tmp_path, regions):
        # A participant that violates the arena contract aborts the run after
        # every region is mapped and both children are live — the path where
        # release happens on the way out rather than out of a failed setup.
        m = Manifest(duration_ns=30_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("payload", schema="big.Payload", transport="shm")
        m.add_process(
            "fault",
            command=participant("protocol_fault.py") + ["stale"],
            step_period_ns=10_000_000,
            publishes=["payload"],
            shim=True,
        )
        proc = run_sil(m.write(tmp_path / "m.json").path, env=scoped_to(regions))
        assert proc.returncode == 1, proc.stderr
        assert "stale arena" in proc.stderr
        assert leftovers(regions) == []

    def test_unusable_temp_dir_fails_the_clock_region_as_a_run_error(
        self, run_sil, tmp_path
    ):
        # The clock region reports through the exception class its call site
        # already uses: a run failure (exit 1), unlike an arena's exit 2.
        m = Manifest(duration_ns=30_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("mirror", schema="big.Payload")
        m.add_process(
            "sink",
            command=participant("array_echo.py"),
            step_period_ns=10_000_000,
            publishes=["mirror"],
            shim=True,
        )
        proc = run_sil(
            m.write(tmp_path / "m.json").path,
            env=scoped_to(tmp_path / "does-not-exist"),
        )
        assert proc.returncode == 1, proc.stderr
        assert "participant 'sink': clock region: mkostemp failed" in proc.stderr
        assert os.strerror(errno.ENOENT) in proc.stderr


# 64 MiB: larger than the small file system below on both platforms.
LARGE_SCHEMAS = {
    "big.Large": {"fields": [{"name": "bulk", "type": "u8", "count": 64 << 20}]}
}


@contextlib.contextmanager
def small_file_system(tmp_path):
    """A 20 MiB file system, and the command prefix that sees it mounted.

    macOS mounts an APFS disk image without privileges. Linux mounts a tmpfs
    in a user and mount namespace. The test skips when the host allows neither.
    """
    mount = tmp_path / "small"
    mount.mkdir()
    if sys.platform == "darwin":
        image = tmp_path / "small.dmg"
        made = subprocess.run(
            ["hdiutil", "create", "-size", "20m", "-fs", "APFS",
             "-volname", "silsmall", str(image)],
            capture_output=True, text=True,
        )
        attached = made.returncode == 0 and subprocess.run(
            ["hdiutil", "attach", "-nobrowse", "-mountpoint", str(mount),
             str(image)],
            capture_output=True, text=True,
        ).returncode == 0
        if not attached:
            pytest.skip("cannot mount a disk image without privileges")
        try:
            yield mount, []
        finally:
            subprocess.run(["hdiutil", "detach", "-force", str(mount)],
                           capture_output=True)
        return
    prefix = [
        "unshare", "--user", "--map-root-user", "--mount", "sh", "-c",
        'mount -t tmpfs -o size=20m tmpfs "$1" && shift && exec "$@"', "sh",
        str(mount),
    ]
    try:
        probe = subprocess.run([*prefix, "true"], capture_output=True, text=True)
    except FileNotFoundError:
        pytest.skip("no unshare command")
    if probe.returncode != 0:
        pytest.skip(f"cannot mount a tmpfs without privileges: {probe.stderr}")
    yield mount, prefix


def test_an_arena_larger_than_the_temp_file_system_fails_at_startup(
    sil_run, tmp_path
):
    # The blocks are reserved when the Arena is created. A sparse Arena would
    # get them at the first write through the mapping, and a full file system
    # then ends the runner on Linux with SIGBUS and no diagnostic.
    m = Manifest(duration_ns=30_000_000)
    m.add_schemas(LARGE_SCHEMAS)
    m.add_channel("large", schema="big.Large", transport="shm")
    m.add_process(
        "sink",
        command=participant("array_echo.py"),
        step_period_ns=10_000_000,
        subscribes=[SubscriberRoute("large", capacity=COMPAT_ROUTE_CAPACITY)],
    )
    manifest = m.write(tmp_path / "m.json").path
    with small_file_system(tmp_path) as (mount, prefix):
        proc = subprocess.run(
            [*prefix, str(sil_run), str(manifest), "-o",
             str(tmp_path / "out.mcap")],
            capture_output=True, text=True, cwd=tmp_path,
            env={**os.environ, "TMPDIR": str(mount)},
        )
        assert leftovers(mount) == []
    assert proc.returncode == 2, proc.stderr
    assert "participant 'sink' channel 'large': arena: " in proc.stderr
    assert os.strerror(errno.ENOSPC) in proc.stderr
