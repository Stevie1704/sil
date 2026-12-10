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
    ValueError of `json.loads`. A non-finite number is reported before a
    repeated key, and the first one in the text is reported.
    `parse_float` and `parse_int` work as in `json.loads`; a non-float value
    they return is not checked for finiteness.
    """
    repeated = _RepeatRecorder()
    non_finite = _NonFiniteRecorder()
    doc = json.loads(
        text,
        parse_float=non_finite.float_hook(parse_float if parse_float is not None
                                     else float),
        parse_int=non_finite.int_hook(parse_int if parse_int is not None else int),
        parse_constant=non_finite.constant_hook,
        object_pairs_hook=repeated)
    if non_finite.found:
        raise _located(doc, non_finite.found[0])
    if repeated.found:
        raise RepeatedKey(_repeats(doc, repeated.found))
    return doc


class _NonFinite:
    """Stands in the document for a non-finite number, so that its location
    can be found after the parse."""

    def __init__(self, message: str):
        self.message = message


class _NonFiniteRecorder:
    """Parse hooks that put a _NonFinite in place of each non-finite number
    and record it."""

    def __init__(self):
        self.found: list[_NonFinite] = []

    def _mark(self, message: str) -> _NonFinite:
        self.found.append(_NonFinite(message))
        return self.found[-1]

    def constant_hook(self, text: str):
        return self._mark(f"invalid literal '{text}'")

    def float_hook(self, parse):
        def parse_finite(text: str):
            if not math.isfinite(float(text)):
                return self._mark(_overflow(text))
            return self._checked(text, parse(text))
        return parse_finite

    def int_hook(self, parse):
        return lambda text: self._checked(text, parse(text))

    def _checked(self, text: str, value):
        if isinstance(value, float) and not math.isfinite(value):
            return self._mark(_overflow(text))
        return value


def _overflow(text: str) -> str:
    return f"number overflow parsing '{text}'"


def _located(doc, marker: _NonFinite) -> NonFiniteNumber:
    # A marker inside a dropped first definition is not in `doc`.
    for path, container in _containers(doc):
        for token, child in _items(container):
            if child is marker:
                return NonFiniteNumber(f"{marker.message} at "
                                       f"'{pointer(path + (token,))}'")
    if doc is marker:
        return NonFiniteNumber(f"{marker.message} at ''")
    return NonFiniteNumber(marker.message)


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


def _items(container):
    return container.items() if isinstance(container, dict) \
        else enumerate(container)


def _containers(value, path=()):
    """Each object and array in `value` with its path; nothing for a
    scalar."""
    if isinstance(value, (dict, list)):
        yield path, value
        for token, child in _items(value):
            yield from _containers(child, path + (token,))


def _repeats(doc, found) -> list[tuple[tuple, str]]:
    # An object inside a dropped first definition is not in `doc`; the repeat
    # that dropped it is reported.
    paths = {id(container): path for path, container in _containers(doc)}
    return [(paths[id(obj)], key) for obj, key in found if id(obj) in paths]
