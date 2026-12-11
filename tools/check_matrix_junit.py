"""Check the result of each case in a `sil bundle matrix` junit.xml (issue #446).

    python3 tools/check_matrix_junit.py matrix/junit.xml library=pass wrong-lock=error

A result is `pass`, `failure`, `error` or `skipped`. Exit 1, with one line for
each difference, when a case has another result, has no testcase, has more
than one testcase, or is not expected. Exit 2 when the arguments are wrong or the file cannot be read.
Standard library only: the CI runner has no SiL installation.
"""

from __future__ import annotations

import sys
from xml.etree import ElementTree

RESULTS = ("failure", "error", "skipped")
MISSING = "no testcase"


def results(junit: str) -> tuple[dict[str, str], list[str]]:
    """The result of each testcase name, and the names that occur more than once."""
    found = {}
    repeated = []
    for testcase in ElementTree.parse(junit).iter("testcase"):
        name = testcase.get("name")
        if name in found and name not in repeated:
            repeated.append(name)
        kinds = [child.tag for child in testcase if child.tag in RESULTS]
        found[name] = kinds[0] if kinds else "pass"
    return found, repeated


def main(argv: list[str]) -> int:
    if len(argv) < 2 or not all("=" in item for item in argv[1:]):
        sys.stderr.write(__doc__)
        return 2
    expected = dict(item.split("=", 1) for item in argv[1:])
    try:
        found, repeated = results(argv[0])
    except (OSError, ElementTree.ParseError) as e:
        sys.stderr.write(f"cannot read {argv[0]}: {e}\n")
        return 2
    differences = [f"{name}: more than one testcase" for name in repeated]
    differences += [f"{name}: expected {expected.get(name, MISSING)}, "
                   f"got {found.get(name, MISSING)}"
                   for name in [*expected, *(name for name in found if name not in expected)]
                   if expected.get(name, MISSING) != found.get(name, MISSING)]
    for line in differences:
        sys.stderr.write(line + "\n")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
