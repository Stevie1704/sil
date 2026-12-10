"""Process participant that lists the descriptors it got when it started.

argv[1] is the report path. The report is a JSON object: each open
descriptor above 2 maps to its kind (fifo, file or other). The participant
writes it before the participant library opens anything, so each entry came
from the process that started this one.

The optional argv[2] is a second report path. It gets the kinds of
descriptors 0, 1 and 2 in the same shape, and the probe writes a line to its
stderr.
"""

import json
import os
import stat
import sys
from pathlib import Path

# Far above each descriptor that a test Run opens.
HIGHEST_PROBED = 1024


def kind(mode):
    if stat.S_ISFIFO(mode):
        return "fifo"
    return "file" if stat.S_ISREG(mode) else "other"


def open_descriptors(numbers):
    found = {}
    for fd in numbers:
        try:
            found[fd] = kind(os.fstat(fd).st_mode)
        except OSError:
            continue
    return found


Path(sys.argv[1]).write_text(
    json.dumps(open_descriptors(range(3, HIGHEST_PROBED))))
if len(sys.argv) > 2:
    Path(sys.argv[2]).write_text(json.dumps(open_descriptors(range(3))))
    print("descriptor probe stderr", file=sys.stderr, flush=True)

from sil.participant import StepParticipant, run  # noqa: E402


class DescriptorProbe(StepParticipant):
    def on_step(self, t, dt, inputs):
        return []


if __name__ == "__main__":
    run(DescriptorProbe())
