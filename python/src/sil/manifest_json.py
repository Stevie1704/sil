"""Read Manifest JSON as the kernel's parser reads it (#390, #394).

`json.loads` keeps the last value of a repeated key and says nothing. The
kernel refuses such a Manifest, so every tool that reads a Manifest, or JSON
that goes into one, reads it with `loads` and gives the kernel's verdict.
`loads` is the shared strict reader (`strict_json`) plus the kernel's rules
for a byte order mark, a lone surrogate and 64-bit integers.
"""

from __future__ import annotations

import json

from ._schema_types import INT_RANGES
from .strict_json import RepeatedKey, pointer
from . import strict_json

__all__ = ["LoneSurrogate", "RepeatedKey", "loads", "pointer"]


class LoneSurrogate(ValueError):
    """A string has half of a surrogate pair only."""

    def __init__(self):
        super().__init__("a string has a lone surrogate escape")


def loads(text: str | bytes):
    """The document in `text`; ValueError if the kernel refuses it."""
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    try:
        doc = strict_json.loads(text, parse_int=_parse_int)
    except RepeatedKey:
        _refuse_lone_surrogate(json.loads(text))
        raise
    _refuse_lone_surrogate(doc)
    return doc


def _refuse_lone_surrogate(doc) -> None:
    # A lone surrogate is reported before a repeated key, as before #421.
    try:
        json.dumps(doc, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        raise LoneSurrogate() from None


def _parse_int(text: str):
    # The kernel's JSON parser keeps an integer outside the 64-bit ranges as a
    # floating-point number, which no integer key accepts.
    value = int(text)
    low, high = INT_RANGES["i64"][0], INT_RANGES["u64"][1]
    return value if low <= value <= high else float(text)
