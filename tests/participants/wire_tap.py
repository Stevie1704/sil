"""Relay the kernel's request lines to a Step client and log its input wire.

argv: the log path, then the command of the client. The client answers the
kernel directly on the inherited stdout. The log has the same shape as the
log of protocol_probe.py: one entry per Step with `t`, the raw `in` array,
the offered `protocol` and the Arena shapes. Thus a test can check the wire
that a real C or Python receiver negotiated (#463).
"""

import json
import os
import subprocess
import sys


def _arena_shapes(init: dict) -> dict:
    return {
        channel: {
            "capacity": info["shm_capacity"],
            "slots": info["shm_slots"],
            "file_size": os.path.getsize(info["shm_path"]),
        }
        for channel, info in init["channels"].items()
        if info.get("transport") == "shm"
    }


def main(log_path: str, *command: str) -> int:
    client = subprocess.Popen(command, stdin=subprocess.PIPE)
    steps = []
    protocol, arenas = None, {}
    for line in sys.stdin.buffer:
        message = json.loads(line)
        if message["op"] == "init":
            protocol, arenas = message.get("protocol"), _arena_shapes(message)
        elif message["op"] == "step":
            steps.append({"t": message["t"], "in": message["in"],
                          "protocol": protocol, "arenas": arenas})
        client.stdin.write(line)
        client.stdin.flush()
        if message["op"] == "shutdown":
            break
    client.stdin.close()
    with open(log_path, "w") as log:
        json.dump(steps, log)
    return client.wait()


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
