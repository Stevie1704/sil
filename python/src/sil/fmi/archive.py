"""The extracted FMU archives, and how long they live.

An FMU is a zip archive, and driving one means reading files out of it, so
every Run unpacks each archive before anything is loaded. The kernel starts
this process in its kernel-owned Run working directory, so an extraction is
inside the tree the kernel removes after reaping us; `TemporaryDirectory`'s own
cleanup is an eager optimization for a cooperative shutdown, not the guarantee.

Two instances of one FMU are two extractions of it: they are told apart by
where they were extracted, and nothing one of them writes belongs to the other.
"""

from __future__ import annotations

import tempfile
import zipfile
import zlib
from pathlib import Path

from sil.participant import ManifestError


class Extraction:
    """One participant's unpacked archives, dropped together at the end."""

    def __init__(self, parent: Path | None = None) -> None:
        # A participant extracts into its Run working directory, which the
        # kernel removes; any other caller names where it extracts.
        self._directory = tempfile.TemporaryDirectory(
            prefix="sil-fmu-", dir=Path.cwd() if parent is None else parent
        )
        self.root = Path(self._directory.name)

    def unpack(self, archive: Path, instance: str = "") -> Path:
        """Extract one archive, under its instance name where it has one."""
        extracted = self.root / instance if instance else self.root
        try:
            if instance:
                extracted.mkdir()
            with zipfile.ZipFile(archive) as opened:
                opened.extractall(extracted)
        # The member errors: unsupported compression, encryption, and
        # corrupt compressed data.
        except (OSError, zipfile.BadZipFile, NotImplementedError, RuntimeError,
                EOFError, zlib.error) as error:
            named = f" of instance {instance!r}" if instance else ""
            raise ManifestError(
                f"cannot read FMU {str(archive)!r}{named}: {error}"
            ) from error
        return extracted

    @staticmethod
    def resource_path(extracted: Path) -> Path | None:
        """The archive's optional resources directory, for FMI instantiation."""
        resources = extracted / "resources"
        return resources if resources.is_dir() else None

    def cleanup(self) -> None:
        self._directory.cleanup()
