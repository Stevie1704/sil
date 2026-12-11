"""Build the heartbeat C Process participant, and write the Manifest of its Run.

    python3 manifest.py manifest.json
    sil manifest validate manifest.json
    sil check manifest.json

The program is compiled with `$CC` (default `cc`) against the Step client
header and library of the SiL installation beside `sil-run`
(`include/sil/step_client.h`, `lib/libsil_step_client.a`). `silschema`,
installed beside `sil-run`, generates `heartbeat_messages.h` from
`schemas.json`. Add flags with `$CFLAGS`.
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from sil.manifest import Manifest

HERE = Path(__file__).resolve().parent
STEP_PERIOD_NS = 10_000_000


def sil_prefix() -> Path:
    runner = shutil.which("sil-run")
    if runner is None:
        sys.exit("manifest.py: put the bin directory of the SiL installation "
                 "(sil-run, silschema) on PATH.")
    return Path(runner).resolve().parent.parent


def step_client_library(prefix: Path) -> Path:
    for libdir in ("lib", "lib64"):
        library = prefix / libdir / "libsil_step_client.a"
        if library.is_file():
            return library
    sys.exit(f"manifest.py: {prefix} has no libsil_step_client.a. Install "
             "the native development archive of SiL.")


def run(command: list[str]) -> None:
    if subprocess.run(command).returncode != 0:
        sys.exit(f"manifest.py: failed: {shlex.join(command)}")


def build_program() -> Path:
    prefix = sil_prefix()
    library = step_client_library(prefix)
    header = HERE / "heartbeat_messages.h"
    run([str(prefix / "bin" / "silschema"), str(HERE / "schemas.json"),
         str(header)])
    program = HERE / "heartbeat"
    run([os.environ.get("CC", "cc"), "-std=c11", "-O2",
         *shlex.split(os.environ.get("CFLAGS", "")),
         f"-I{prefix / 'include'}", f"-I{HERE}",
         str(HERE / "participant.c"), str(library), "-o", str(program)])
    return program


def build(out: Path, program: Path) -> Manifest:
    m = Manifest(duration_ns=1_000_000_000)
    m.add_schemas(json.loads((HERE / "schemas.json").read_text()))
    m.add_channel("heartbeat.out", schema="heartbeat.Beat")
    # A relative path in a command resolves against the Manifest's directory
    # when it has a "/". The "./" keeps a program beside the Manifest a path.
    m.add_process(
        "heartbeat",
        command=["./" + os.path.relpath(program, out.resolve().parent)],
        step_period_ns=STEP_PERIOD_NS,
        publishes=["heartbeat.out"],
    )
    return m


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "manifest.json")
    print(build(out, build_program()).write(out).hash)
