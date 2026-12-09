"""Read a JSON input document strictly (#394, #421).

`json.loads` keeps the last value of a repeated key and says nothing, and it
accepts `NaN`, `Infinity` and a number such as `1e999` that overflows to
infinity. Every tool that reads a JSON input document reads it with `loads`,
which refuses all of these and names where they are.
"""

from __future__ import annotations

import json
import math


class StrictViolation(ValueError):
    """The document breaks a rule that `json.loads` does not check. Its
    message is the same in every tool that reads the document."""


class RepeatedKey(StrictViolation):
    """An object repeats a key. Each item of `repeats` is (object path, key).
    """

    def __init__(self, repeats: list[tuple[tuple, str]]):
        self.repeats = repeats
        super().__init__("; ".join(f"object '{pointer(path)}' repeats key "
                                   f"'{key}'" for path, key in repeats))


class NonFiniteNumber(StrictViolation):
    """A number is `NaN`, an infinity, or overflows to an infinity."""


def pointer(tokens: tuple) -> str:
    """The JSON Pointer (RFC 6901) of a path."""
    return "".join("/" + str(token).replace("~", "~0").replace("/", "~1")
                   for token in tokens)


def loads(text: str, *, parse_float=None, parse_int=None):
    """The document in `text`.

    Raises a StrictViolation (RepeatedKey or NonFiniteNumber), or the
    ValueError of `json.loads`.
    `parse_float` and `parse_int` work as in `json.loads`; a non-float value
    they return is not checked for finiteness.
    """
    repeated = _RepeatRecorder()
    doc = json.loads(text, parse_float=_finite_float(parse_float or float),
                     parse_int=_finite_int(parse_int or int),
                     parse_constant=_refuse_constant,
                     object_pairs_hook=repeated)
    if repeated.found:
        raise RepeatedKey(_repeats(doc, repeated.found))
    return doc


def _finite_float(parse):
    def parse_finite(text: str):
        if not math.isfinite(float(text)):
            raise _overflow(text)
        return parse(text)
    return parse_finite


def _finite_int(parse):
    def parse_finite(text: str):
        value = parse(text)
        if isinstance(value, float) and not math.isfinite(value):
            raise _overflow(text)
        return value
    return parse_finite


def _overflow(text: str) -> NonFiniteNumber:
    return NonFiniteNumber(f"number overflow parsing '{text}'")


def _refuse_constant(text: str):
    raise NonFiniteNumber(f"invalid literal '{text}'")


class _RepeatRecorder:
    """`object_pairs_hook` that keeps the last value of a repeated key, as the
    kernel's JSON parser does, and records each repeat."""

    def __init__(self):
        self.found: list[tuple[dict, str]] = []

    def __call__(self, pairs) -> dict:
        obj = {}
        for key, value in pairs:
            if key in obj:
                self.found.append((obj, key))
            obj[key] = value
        return obj


def _container_paths(value, path=()):
    """The path of every object and array in `value`, by object identity."""
    paths = {id(value): path}
    items = value.items() if isinstance(value, dict) else enumerate(value)
    for token, child in items:
        if isinstance(child, (dict, list)):
            paths.update(_container_paths(child, path + (token,)))
    return paths


def _repeats(doc, found) -> list[tuple[tuple, str]]:
    # An object inside a dropped first definition is not in `doc`; the repeat
    # that dropped it is reported.
    paths = _container_paths(doc) if isinstance(doc, (dict, list)) else {}
    return [(paths[id(obj)], key) for obj, key in found if id(obj) in paths]
