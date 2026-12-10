"""Raw step-protocol participant that breaks one response-line rule.

Usage: framing_fault.py <mode> [argument] [delay_ms]

Every Step publishes one toy.Counter on each output Channel, with `seq` set
to the Step's virtual time, unless the mode says otherwise.

  ready <delay_ms>         write a second line `delay_ms` after `ready`
  extra <at_ns> <delay_ms> at the first Step at or after `at_ns`, write a copy
                           of the step_done line `delay_ms` after it; 0 writes
                           both lines in one write
  junk <at_ns> <count>     at the first Step at or after `at_ns`, write
                           `count` bytes without a newline after the
                           step_done line, in the same write
  slow <delay_ms>          sleep `delay_ms` in every Step, so the kernel waits
  data <base64>            publish the given `data` string on each output
"""

import base64
import json
import os
import struct
import sys
import time


def counter(seq: int) -> str:
    return base64.b64encode(struct.pack("<Qq", seq, -seq)).decode()


def write_lines(lines: list[str], delay_ms: int) -> None:
    """Write the lines in one write, or the extra lines after a delay."""
    if delay_ms == 0:
        os.write(1, "".join(line + "\n" for line in lines).encode())
        return
    os.write(1, (lines[0] + "\n").encode())
    time.sleep(delay_ms / 1000)
    for line in lines[1:]:
        os.write(1, (line + "\n").encode())


def main(argv: list[str]) -> None:
    mode = argv[0]
    outputs: list[str] = []
    extra_sent = False
    for line in sys.stdin:
        message = json.loads(line)
        op = message["op"]
        if op == "init":
            outputs = [
                name for name, channel in message["channels"].items()
                if channel["direction"] == "out"
            ]
            ready = json.dumps({"op": "ready"})
            if mode == "ready":
                write_lines([ready, ready], int(argv[1]))
            else:
                write_lines([ready], 0)
        elif op == "step":
            t = message["t"]
            data = argv[1] if mode == "data" else counter(t)
            done = json.dumps(
                {"op": "step_done",
                 "out": [{"ch": ch, "data": data} for ch in outputs]}
            )
            if mode == "slow":
                time.sleep(int(argv[1]) / 1000)
            if mode == "extra" and not extra_sent and t >= int(argv[1]):
                extra_sent = True
                write_lines([done, done], int(argv[2]))
            elif mode == "junk" and not extra_sent and t >= int(argv[1]):
                extra_sent = True
                os.write(1, (done + "\n" + "x" * int(argv[2])).encode())
            else:
                write_lines([done], 0)
        elif op == "shutdown":
            return


if __name__ == "__main__":
    main(sys.argv[1:])
