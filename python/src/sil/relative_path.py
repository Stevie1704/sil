"""Check that a listed path names a file inside its directory (#422)."""

from __future__ import annotations

from pathlib import PurePosixPath


def is_inside(name: str) -> bool:
    """True when `name` is a relative POSIX path below its directory.

    An absolute path, a `..` part and the empty path, which names the
    directory itself, are not inside."""
    path = PurePosixPath(name)
    return not path.is_absolute() and ".." not in path.parts and bool(
        path.parts)
