"""Start a Step client fixture on the endpoint that SIL_STEP_CLIENT selects.

argv: the C fixture binary, the Python fixture script, then the fixture's
arguments. SIL_STEP_CLIENT is `c` or `python`. The command is the same for
both endpoints, so two Runs of one unchanged Manifest give Recordings that a
test can compare byte for byte (#463).
"""

import os
import sys


def main(c_binary: str, python_script: str, *args: str) -> None:
    client = os.environ.get("SIL_STEP_CLIENT")
    if client == "c":
        os.execv(c_binary, [c_binary, *args])
    if client == "python":
        os.execv(sys.executable, [sys.executable, python_script, *args])
    sys.exit(f"step_client_select: SIL_STEP_CLIENT is {client!r}, "
             "not 'c' or 'python'")


if __name__ == "__main__":
    main(*sys.argv[1:])
