"""Process participant that lists the targets of its /proc/self/fd entries.

argv[1] is the report path. The report is a JSON list of the link targets
of every descriptor in /proc/self/fd, read when the participant starts and
before the participant library opens anything. Linux only.
"""

import json
import os
import sys
from pathlib import Path


def descriptor_targets():
    targets = []
    for entry in os.listdir("/proc/self/fd"):
        try:
            targets.append(os.readlink(f"/proc/self/fd/{entry}"))
        except OSError:
            # The descriptor of the directory listing is gone again.
            continue
    return targets


Path(sys.argv[1]).write_text(json.dumps(descriptor_targets()))

from sil.participant import StepParticipant, run  # noqa: E402


class ProcFdProbe(StepParticipant):
    def on_step(self, t, dt, inputs):
        return []


if __name__ == "__main__":
    run(ProcFdProbe())
