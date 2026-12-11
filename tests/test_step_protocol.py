"""Conformance cases for the C++ and Python step transport codecs."""

import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from sil import schema
from sil.manifest import Manifest, SubscriberRoute
from sil.participant import (
    ParticipantFailure,
    _Arena,
    _StepCodec,
)
from sil.testing import participant_command

from conftest import BUILD_DIR, COMPAT_ROUTE_CAPACITY, ROOT
from test_run_boundary import ARRAY_SCHEMAS, ARRAY_TYPES, read_mcap
from toys import toy_manifest


def payload(message_id):
    """Build the fixed-layout payload used by the process fixtures."""
    return {
        "id": message_id,
        "blob": bytes((message_id + k) % 256 for k in range(4)),
        "samples": [float(message_id * 10 + k) for k in range(8)],
    }


def _python_codec(tmp_path, arena_channels, *, slots=1):
    """Return a Python codec and its mappings, closing arenas after use."""
    types = schema.load(ARRAY_SCHEMAS)
    arenas = {}
    for channel in arena_channels:
        capacity = types["big.Payload"].size
        path = tmp_path / f"{channel}.arena"
        path.write_bytes(b"\0" * ((struct.calcsize("<QQ") + capacity) * slots))
        arenas[channel] = _Arena(str(path), capacity, slots)
    codec = _StepCodec(
        {channel: types["big.Payload"] for channel in ("left", "right", "payload")},
        arenas,
        indexed_slots=slots > 1,
    )
    return codec, arenas, types["big.Payload"]


class TestPythonStepCodec:
    """Exercise the child-side mirror of each protocol representation."""

    @pytest.mark.parametrize("arena_channels", [(), ("payload",)])
    def test_single_payload_round_trips_inline_or_arena(
        self, tmp_path, arena_channels
    ):
        codec, arenas, message_type = _python_codec(tmp_path, arena_channels)
        try:
            encoded = codec.encode_outputs([("payload", payload(7))])[0]
            assert ("shm_seq" in encoded) is bool(arena_channels)
            if arena_channels:
                assert "shm_slot" not in encoded
            encoded["t"] = 123
            decoded = codec.decode_inputs([encoded])
            assert decoded[0].channel == "payload"
            assert decoded[0].publish_ns == 123
            assert message_type.pack(**decoded[0].data) == message_type.pack(
                **payload(7)
            )
        finally:
            for arena in arenas.values():
                arena.close()

    def test_burst_uses_declared_slots_then_falls_back_and_resets(self, tmp_path):
        codec, arenas, _ = _python_codec(tmp_path, ("payload",), slots=2)
        try:
            first = codec.encode_outputs(
                [
                    ("payload", payload(1)),
                    ("payload", payload(2)),
                    ("payload", payload(3)),
                ]
            )
            second = codec.encode_outputs([("payload", payload(4))])
            assert ["shm_seq" in item for item in first] == [True, True, False]
            assert [item.get("shm_slot") for item in first] == [0, 1, None]
            assert "shm_seq" in second[0]
            assert second[0]["shm_slot"] == 0
            assert second[0]["shm_seq"] > first[0]["shm_seq"]
        finally:
            for arena in arenas.values():
                arena.close()

    def test_protocol_one_uses_only_slot_zero_of_a_multislot_arena(
        self, tmp_path
    ):
        """Without `shm_slot` an output names slot 0 (#463)."""
        types = schema.load(ARRAY_SCHEMAS)
        message_type = types["big.Payload"]
        stride = struct.calcsize("<QQ") + message_type.size
        path = tmp_path / "payload.arena"
        path.write_bytes(b"\0" * (2 * stride))
        arena = _Arena(str(path), message_type.size, 2)
        codec = _StepCodec({"payload": message_type}, {"payload": arena})
        try:
            encoded = codec.encode_outputs(
                [("payload", payload(1)), ("payload", payload(2))]
            )
        finally:
            arena.close()
        assert ["shm_seq" in item for item in encoded] == [True, False]
        assert "shm_slot" not in encoded[0]
        assert path.read_bytes()[stride:] == b"\0" * stride

    def test_mixed_channels_honour_each_message_representation(self, tmp_path):
        codec, arenas, _ = _python_codec(tmp_path, ("left",))
        try:
            encoded = codec.encode_outputs([
                ("left", payload(0)),
                ("right", payload(1)),
                ("left", payload(2)),
                ("right", payload(3)),
            ])
            assert ["shm_seq" in item for item in encoded] == [
                True, False, False, False
            ]
            for index, item in enumerate(encoded):
                item["t"] = index
            assert [item.data["id"] for item in codec.decode_inputs(encoded)] == [
                0, 1, 2, 3
            ]
        finally:
            for arena in arenas.values():
                arena.close()

    def test_stale_sequence_and_capacity_are_runtime_failures(self, tmp_path):
        codec, arenas, message_type = _python_codec(tmp_path, ("payload",))
        try:
            with pytest.raises(ParticipantFailure, match="stale arena"):
                codec.decode_inputs([
                    {"ch": "payload", "t": 0, "shm_seq": 1}
                ])
            with pytest.raises(ParticipantFailure, match="payload exceeds arena capacity"):
                arenas["payload"].write(b"x" * (message_type.size + 1))
        finally:
            for arena in arenas.values():
                arena.close()

    def test_each_slot_has_an_independent_freshness_marker(self, tmp_path):
        codec, arenas, _ = _python_codec(tmp_path, ("payload",), slots=2)
        try:
            encoded = codec.encode_outputs([
                ("payload", payload(1)),
                ("payload", payload(2)),
            ])
            with pytest.raises(ParticipantFailure, match="stale arena slot 1"):
                codec.decode_inputs([{
                    **encoded[1],
                    "t": 0,
                    "shm_seq": encoded[0]["shm_seq"],
                }])
        finally:
            for arena in arenas.values():
                arena.close()


# The child endpoints of the Step protocol. Each fixture exists for both: the
# Python one in tests/participants/, the C one (on the Step client, #444) in
# tests/fixtures/participants/step_client_*.c.
CLIENTS = ("python", "c")
# The endpoint that SIL_STEP_CLIENT selects at Run time, with one command.
SELECTED = "selected"
PARTICIPANTS = ROOT / "tests" / "participants"


def _participant_command(client, fixture, *args):
    """The command of one fixture participant on the `client` endpoint."""
    script = str(PARTICIPANTS / f"{fixture}.py")
    binary = str(BUILD_DIR / f"step_client_{fixture}")
    if client == "python":
        return [sys.executable, script, *args]
    if client == SELECTED:
        return [sys.executable, str(PARTICIPANTS / "step_client_select.py"),
                binary, script, *args]
    return [binary, *args]


def _run_each_client(run_sil, manifest_path, tmp_path):
    """Run one unchanged Manifest on each endpoint; the Recording bytes."""
    recordings = {}
    for client in CLIENTS:
        proc = run_sil(manifest_path, tmp_path / f"{client}.mcap",
                       env={**os.environ, "SIL_STEP_CLIENT": client})
        assert proc.returncode == 0, proc.stderr
        recordings[client] = proc.mcap_path
    return recordings


def _cpp_manifest(*, transport, source, sink=None, client="python"):
    """Build a process route for the kernel-side codec conformance cases."""
    m = Manifest(duration_ns=30_000_000)
    m.add_schemas(ARRAY_SCHEMAS)
    m.add_channel("payload", schema="big.Payload", transport=transport)
    m.add_process(
        "source",
        command=_participant_command(client, source),
        step_period_ns=10_000_000,
        publishes=["payload"],
    )
    if sink is not None:
        m.add_channel("mirror", schema="big.Payload", transport=transport)
        m.add_process(
            "sink",
            command=_participant_command(client, sink),
            step_period_ns=10_000_000,
            subscribes=[SubscriberRoute("payload", capacity=COMPAT_ROUTE_CAPACITY)],
            publishes=["mirror"],
        )
    return m


def _mixed_manifest(*, left_transport, client="python"):
    """Interleave two Channels, `left` with `left_transport`, into one echo."""
    m = Manifest(duration_ns=30_000_000)
    m.add_schemas(ARRAY_SCHEMAS)
    m.add_channel("left", schema="big.Payload", transport=left_transport)
    m.add_channel("right", schema="big.Payload")
    m.add_channel("mirror", schema="big.Payload", transport=left_transport)
    m.add_process(
        "source",
        command=_participant_command(client, "multi_channel_burst_source"),
        step_period_ns=10_000_000,
        publishes=["left", "right"],
    )
    m.add_process(
        "sink",
        command=_participant_command(client, "array_echo"),
        step_period_ns=10_000_000,
        subscribes=[
            SubscriberRoute("left", capacity=COMPAT_ROUTE_CAPACITY),
            SubscriberRoute("right", capacity=COMPAT_ROUTE_CAPACITY),
        ],
        publishes=["mirror"],
    )
    return m


def _recorded_message_ids(mcap_path, channel):
    """Read fixed-layout message IDs from one recorded channel."""
    _, messages = read_mcap(mcap_path)
    return [
        ARRAY_TYPES["big.Payload"].unpack(data)["id"]
        for name, _, data in messages
        if name == channel
    ]


class TestCppStepCodec:
    """Exercise the kernel codec through the real process-participant boundary."""

    @pytest.mark.parametrize(
        ("transport", "client"),
        [(transport, client) for transport in ("inline", "shm") for client in CLIENTS],
    )
    def test_single_payload_round_trip(self, run_sil, tmp_path, transport, client):
        manifest = _cpp_manifest(
            transport=transport, source="array_source", client=client
        )
        proc = run_sil(manifest.write(tmp_path / f"{transport}.json").path)
        assert proc.returncode == 0, proc.stderr
        assert _recorded_message_ids(proc.mcap_path, "payload") == [0, 1, 2]

    @pytest.mark.parametrize("transport", ["inline", "shm"])
    @pytest.mark.parametrize(
        ("shape", "mirror_ids"),
        [
            ("single", [0, 1]),
            ("burst", [0, 1, 2, 3]),
            ("mixed", list(range(8))),
        ],
    )
    def test_c_client_records_what_the_python_client_records(
        self, run_sil, tmp_path, shape, mirror_ids, transport
    ):
        """The C client is a second endpoint, not a second behavior (#444).

        On `shm` the burst and mixed shapes use both Arena slots and the
        inline fallback in each direction (#445). One unchanged Manifest
        gives the same Recording bytes on both endpoints (#463)."""
        if shape == "mixed":
            manifest = _mixed_manifest(left_transport=transport, client=SELECTED)
        else:
            manifest = _cpp_manifest(
                transport=transport,
                source="array_source" if shape == "single" else "burst_array_source",
                sink="array_echo",
                client=SELECTED,
            )
        recordings = _run_each_client(
            run_sil, manifest.write(tmp_path / f"{shape}.json").path, tmp_path
        )
        assert _recorded_message_ids(recordings["c"], "mirror") == mirror_ids
        assert recordings["python"].read_bytes() == recordings["c"].read_bytes()

    def test_c_client_carries_a_legacy_manifest_without_slots(
        self, run_sil, tmp_path
    ):
        """A legacy Manifest offers protocol 1 and one slot; a burst then
        uses slot 0 and the inline fallback (#445)."""
        manifest = _cpp_manifest(
            transport="shm", source="burst_array_source", sink="array_echo",
            client=SELECTED,
        )
        document = manifest.to_doc()
        for channel in document["channels"].values():
            del channel["slots"]
        path = tmp_path / "legacy.json"
        path.write_text(
            json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n"
        )

        recordings = _run_each_client(run_sil, path, tmp_path)

        assert _recorded_message_ids(recordings["c"], "mirror") == [0, 1, 2, 3]
        assert recordings["python"].read_bytes() == recordings["c"].read_bytes()

    def test_legacy_manifest_without_slots_offers_protocol_one(
        self, run_sil, tmp_path
    ):
        log_path = tmp_path / "legacy-init.json"
        m = Manifest(duration_ns=10_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("payload", schema="big.Payload", transport="shm")
        m.add_process(
            "probe",
            command=[
                sys.executable,
                str(ROOT / "tests" / "participants" / "protocol_probe.py"),
                str(log_path),
                "echo",
            ],
            step_period_ns=10_000_000,
            subscribes=[SubscriberRoute("payload", capacity=COMPAT_ROUTE_CAPACITY)],
        )
        document = m.to_doc()
        del document["channels"]["payload"]["slots"]
        path = tmp_path / "legacy.json"
        path.write_text(
            json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n"
        )

        proc = run_sil(path)

        assert proc.returncode == 0, proc.stderr
        steps = json.loads(log_path.read_text())
        assert steps[0]["protocol"] == 1
        assert steps[0]["arenas"]["payload"]["slots"] == 1

    def test_burst_fallback_and_mixed_channels_preserve_publish_order(
        self, run_sil, tmp_path
    ):
        mixed = _mixed_manifest(left_transport="shm")
        proc = run_sil(mixed.write(tmp_path / "mixed.json").path)
        assert proc.returncode == 0, proc.stderr
        assert _recorded_message_ids(proc.mcap_path, "mirror") == list(range(8))

        inline = _cpp_manifest(
            transport="inline",
            source="burst_array_source",
            sink="array_echo",
        )
        shm = _cpp_manifest(
            transport="shm",
            source="burst_array_source",
            sink="array_echo",
        )
        inline_proc = run_sil(inline.write(tmp_path / "burst-inline.json").path)
        shm_proc = run_sil(shm.write(tmp_path / "burst-shm.json").path)
        assert inline_proc.returncode == 0, inline_proc.stderr
        assert shm_proc.returncode == 0, shm_proc.stderr
        assert _recorded_message_ids(shm_proc.mcap_path, "mirror") == _recorded_message_ids(
            inline_proc.mcap_path, "mirror"
        )
        assert len(_recorded_message_ids(shm_proc.mcap_path, "mirror")) >= 3

    @pytest.mark.parametrize("client", CLIENTS)
    def test_legacy_participant_negotiates_one_slot_over_multislot_manifest(
        self, run_sil, tmp_path, client
    ):
        """An absent ready.protocol keeps the established one-slot wire."""
        log_path = tmp_path / "protocol.json"
        m = Manifest(duration_ns=90_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("left", schema="big.Payload", transport="shm")
        m.add_channel("right", schema="big.Payload")
        m.add_process(
            "source",
            command=_participant_command(client, "multi_channel_burst_source"),
            step_period_ns=10_000_000,
            publishes=["left", "right"],
        )
        m.add_process(
            "probe",
            command=[
                sys.executable,
                str(ROOT / "tests" / "participants" / "protocol_probe.py"),
                str(log_path),
            ],
            step_period_ns=30_000_000,
            subscribes=[
                SubscriberRoute("left", capacity=COMPAT_ROUTE_CAPACITY),
                SubscriberRoute("right", capacity=COMPAT_ROUTE_CAPACITY),
            ],
        )
        proc = run_sil(m.write(tmp_path / "wire.json").path)
        assert proc.returncode == 0, proc.stderr

        steps = json.loads(log_path.read_text())
        populated_steps = [step["in"] for step in steps if step["in"]]
        assert len(populated_steps) >= 2
        for inputs in populated_steps:
            assert all(step["protocol"] == 2 for step in steps)
            assert inputs[0]["ch"] == "left"
            left_items = [item for item in inputs if item["ch"] == "left"]
            assert len(left_items) >= 2
            assert "shm_seq" in left_items[0]
            assert "shm_slot" not in left_items[0]
            assert all(
                "data" in item and "shm_seq" not in item
                for item in left_items[1:]
            )

    @pytest.mark.parametrize("client", CLIENTS)
    def test_cpp_input_wire_uses_declared_slots_then_inline_fallback(
        self, run_sil, tmp_path, client
    ):
        """Protocol 2 uses both declared slots without changing Publish order.

        Both sides are the `client` endpoint: the receiver negotiates the
        wire, and a tap logs it (#463). The `mirror` ids show that the
        receiver read each slot."""
        log_path = tmp_path / "protocol-v2.json"
        m = Manifest(duration_ns=90_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("left", schema="big.Payload", transport="shm")
        m.add_channel("right", schema="big.Payload")
        m.add_channel("mirror", schema="big.Payload")
        m.add_process(
            "source",
            command=_participant_command(client, "multi_channel_burst_source"),
            step_period_ns=10_000_000,
            publishes=["left", "right"],
        )
        m.add_process(
            "probe",
            command=[
                sys.executable,
                str(PARTICIPANTS / "wire_tap.py"),
                str(log_path),
                *_participant_command(client, "array_echo"),
            ],
            step_period_ns=30_000_000,
            subscribes=[
                SubscriberRoute("left", capacity=COMPAT_ROUTE_CAPACITY),
                SubscriberRoute("right", capacity=COMPAT_ROUTE_CAPACITY),
            ],
            publishes=["mirror"],
        )

        proc = run_sil(m.write(tmp_path / "wire-v2.json").path)

        assert proc.returncode == 0, proc.stderr
        mirror_ids = _recorded_message_ids(proc.mcap_path, "mirror")
        assert len(mirror_ids) >= 12
        assert mirror_ids == list(range(len(mirror_ids)))
        steps = json.loads(log_path.read_text())
        populated_steps = [step["in"] for step in steps if step["in"]]
        assert populated_steps
        shape = steps[0]["arenas"]["left"]
        assert shape["slots"] == 2
        # big.Payload is 44 bytes; the slot is padded so slot 1's header is
        # 8-byte aligned, and the Python source strides by the padded size.
        assert ARRAY_TYPES["big.Payload"].size == 44
        assert shape["capacity"] == 48
        assert shape["file_size"] == shape["slots"] * (
            struct.calcsize("<QQ") + shape["capacity"]
        )
        for inputs in populated_steps:
            assert [item["ch"] for item in inputs] == [
                "left", "right"
            ] * (len(inputs) // 2)
            left_items = [item for item in inputs if item["ch"] == "left"]
            assert len(left_items) > 2
            assert [item.get("shm_slot") for item in left_items[:2]] == [0, 1]
            assert all("shm_seq" in item for item in left_items[:2])
            assert all(
                "data" in item and "shm_seq" not in item
                for item in left_items[2:]
            )

    @pytest.mark.parametrize("client", CLIENTS)
    @pytest.mark.parametrize(
        ("mode", "diagnostic"),
        [("stale", "stale arena"), ("capacity", "arena len exceeds capacity")],
    )
    def test_malformed_arena_output_is_a_runtime_failure(
        self, run_sil, tmp_path, mode, diagnostic, client
    ):
        """The Arena path is under TMPDIR. A quote in it is escaped on the
        init line, and the fixture must decode it (#463)."""
        arena_dir = tmp_path / 'arena"dir'
        arena_dir.mkdir()
        m = Manifest(duration_ns=10_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("payload", schema="big.Payload", transport="shm")
        m.add_process(
            "fault",
            command=_participant_command(client, "protocol_fault", mode),
            step_period_ns=10_000_000,
            publishes=["payload"],
        )
        proc = run_sil(m.write(tmp_path / f"{mode}.json").path,
                       env={**os.environ, "TMPDIR": str(arena_dir)})
        assert proc.returncode == 1
        assert diagnostic in proc.stderr


class TestInitializationFailure:
    """A participant that never reaches `ready`, and why it did not.

    A participant that rejects its init line answers `fail`, and the kernel
    calls that a Manifest error — a Manifest that names it this way is
    wrong, not a Run that went wrong. A participant that merely breaks on the
    way up says nothing, and stays an ordinary Run failure.
    """

    def manifest(self, tmp_path, cls: str, client: str = "python") -> Path:
        m = Manifest(duration_ns=10_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("payload", schema="big.Payload")
        m.add_process(
            "starter",
            command=(
                participant_command(
                    ROOT / "tests" / "participants" / "reject_at_init.py", cls
                )
                if client == "python"
                else _participant_command(client, "reject_at_init", cls)
            ),
            step_period_ns=10_000_000,
            publishes=["payload"],
        )
        return m.write(tmp_path / f"{cls}.json").path

    @pytest.mark.parametrize("client", CLIENTS)
    def test_a_rejected_init_line_is_a_manifest_error(
        self, run_sil, tmp_path, client
    ):
        proc = run_sil(self.manifest(tmp_path, "RejectAtInit", client))
        assert proc.returncode == 2, proc.stderr
        assert "starter" in proc.stderr
        assert "refuses its init line" in proc.stderr

    def test_any_other_failure_while_initializing_stays_a_run_failure(
        self, run_sil, tmp_path
    ):
        proc = run_sil(self.manifest(tmp_path, "BreakAtInit"))
        assert proc.returncode == 1, proc.stderr
        assert "broke while initializing" in proc.stderr

    @pytest.mark.parametrize("client", CLIENTS)
    def test_a_reported_initialization_failure_keeps_its_run_diagnostic(
        self, run_sil, tmp_path, client
    ):
        proc = run_sil(self.manifest(tmp_path, "FailAtInit", client))
        assert proc.returncode == 1, proc.stderr
        assert "the participant's own initialization failed" in proc.stderr

    def test_the_c_client_refuses_a_channel_name_with_a_nul_byte(
        self, run_sil, tmp_path
    ):
        """The C API gives names as C strings, so it cannot carry this name
        without truncation (#463). The Python client can."""
        m = Manifest(duration_ns=10_000_000)
        m.add_schemas(ARRAY_SCHEMAS)
        m.add_channel("payload\0suffix", schema="big.Payload")
        m.add_process(
            "source",
            command=_participant_command("c", "array_source"),
            step_period_ns=10_000_000,
            publishes=["payload\0suffix"],
        )
        proc = run_sil(m.write(tmp_path / "nul.json").path)
        assert proc.returncode == 2, proc.stderr
        assert "has a NUL byte in its name" in proc.stderr


FRAMING_FAULT = ROOT / "tests" / "participants" / "framing_fault.py"
FRAMING_PERIOD_NS = 10_000_000


def _failure_report(proc):
    return json.loads(Path(str(proc.mcap_path) + ".failure.json").read_text())


def _recorded_seqs(path, channel):
    _, messages = read_mcap(path)
    return [
        struct.unpack("<Qq", data)[0]
        for topic, _, data in messages
        if topic == channel
    ]


class TestResponseFraming:
    """One response line answers one request (docs/step-protocol.md)."""

    def manifest(self, tmp_path, *args, slow_peer_ms=None, duration_ns=50_000_000):
        m = toy_manifest(duration_ns=duration_ns)
        m.add_channel("ticks", schema="toy.Counter")
        m.add_process(
            "chatty",
            command=[sys.executable, str(FRAMING_FAULT), *map(str, args)],
            step_period_ns=FRAMING_PERIOD_NS,
            publishes=["ticks"],
        )
        if slow_peer_ms is not None:
            # Declared after `chatty`, so it steps after it in each slot and
            # holds the kernel before chatty's next request.
            m.add_process(
                "slow",
                command=[sys.executable, str(FRAMING_FAULT), "slow",
                         str(slow_peer_ms)],
                step_period_ns=FRAMING_PERIOD_NS,
            )
        return m.write(tmp_path / "framing.json").path

    def test_two_lines_for_one_step_fail_and_publish_nothing_from_it(
        self, run_sil, tmp_path
    ):
        proc = run_sil(self.manifest(tmp_path, "extra", 20_000_000, 0))

        assert proc.returncode == 1, proc.stderr
        assert (
            "participant 'chatty': extra data after the step_done response "
            "of Step 2 at virtual time 20000000 ns"
        ) in proc.stderr
        report = _failure_report(proc)
        assert report["category"] == "protocol"
        assert report["participant"] == "chatty"
        assert report["step_index"] == 2
        assert report["virtual_time_ns"] == 20_000_000
        assert _recorded_seqs(proc.mcap_path, "ticks") == [0, 10_000_000]

    def test_a_late_second_line_fails_before_the_next_step(
        self, run_sil, tmp_path
    ):
        proc = run_sil(
            self.manifest(tmp_path, "extra", 20_000_000, 50, slow_peer_ms=200)
        )

        assert proc.returncode == 1, proc.stderr
        assert (
            "extra data after the step_done response of Step 2 at virtual "
            "time 20000000 ns"
        ) in proc.stderr
        report = _failure_report(proc)
        assert report["category"] == "protocol"
        assert report["step_index"] == 2
        assert 30_000_000 not in _recorded_seqs(proc.mcap_path, "ticks")

    def test_an_extra_line_after_ready_fails_initialization(
        self, run_sil, tmp_path
    ):
        proc = run_sil(self.manifest(tmp_path, "ready", 0))

        assert proc.returncode == 1, proc.stderr
        assert (
            "participant 'chatty': extra data after the ready response "
            "during initialization"
        ) in proc.stderr
        report = _failure_report(proc)
        assert report["category"] == "protocol"
        assert report["step_index"] is None

    def test_an_extra_line_after_the_last_step_fails_before_shutdown(
        self, run_sil, tmp_path
    ):
        proc = run_sil(
            self.manifest(tmp_path, "extra", 40_000_000, 50, slow_peer_ms=200)
        )

        assert proc.returncode == 1, proc.stderr
        assert (
            "extra data after the step_done response of Step 4 at virtual "
            "time 40000000 ns"
        ) in proc.stderr
        assert _failure_report(proc)["category"] == "protocol"


    def test_long_extra_data_is_a_protocol_failure_not_a_line_limit(
        self, sil_run, tmp_path
    ):
        # The extra bytes follow a valid line in the same read and are longer
        # than the line limit. They are extra data, not a too long line.
        out = tmp_path / "out.mcap"
        proc = subprocess.run(
            [str(sil_run), str(self.manifest(tmp_path, "junk", 20_000_000, 300)),
             "--max-protocol-line-bytes", "200", "-o", str(out)],
            capture_output=True, text=True, cwd=tmp_path,
        )

        assert proc.returncode == 1, proc.stderr
        report = json.loads(Path(f"{out}.failure.json").read_text())
        assert report["category"] == "protocol"
        assert report["message"] == (
            "participant 'chatty': extra data after the step_done response "
            "of Step 2 at virtual time 20000000 ns"
        )


class TestInlineBase64:
    """Inline payloads are RFC 4648 base64 with optional padding."""

    def manifest(self, tmp_path, data, byte_size):
        m = Manifest(duration_ns=10_000_000)
        m.add_schemas({
            "raw.Bytes": {
                "fields": [
                    {"name": f"b{i}", "type": "u8"} for i in range(byte_size)
                ]
            }
        })
        m.add_channel("bytes", schema="raw.Bytes")
        m.add_process(
            "encoder",
            command=[sys.executable, str(FRAMING_FAULT), "data", data],
            step_period_ns=FRAMING_PERIOD_NS,
            publishes=["bytes"],
        )
        return m.write(tmp_path / "base64.json").path

    @pytest.mark.parametrize(
        ("data", "decoded"),
        [("QUFB", b"AAA"), ("QUE=", b"AA"), ("QUE", b"AA"), ("QQ==", b"A"),
         ("QQ", b"A")],
    )
    def test_padded_and_unpadded_base64_decode(
        self, run_sil, tmp_path, data, decoded
    ):
        proc = run_sil(self.manifest(tmp_path, data, len(decoded)))

        assert proc.returncode == 0, proc.stderr
        _, messages = read_mcap(proc.mcap_path)
        assert [payload for _, _, payload in messages] == [decoded]

    @pytest.mark.parametrize("data", ["QUFB=junk", "QQ=Q", "Q===", "QUFBQ"])
    def test_malformed_base64_is_a_protocol_failure(
        self, run_sil, tmp_path, data
    ):
        proc = run_sil(self.manifest(tmp_path, data, 1))

        assert proc.returncode == 1, proc.stderr
        report = _failure_report(proc)
        assert report["category"] == "protocol"
        assert report["participant"] == "encoder"
        assert report["step_index"] == 0
        assert "participant 'encoder' channel 'bytes': invalid base64" in (
            report["message"]
        )
        assert "during Step 0 at virtual time 0 ns" in report["message"]

    def test_malformed_base64_over_the_inline_budget_is_a_protocol_failure(
        self, sil_run, tmp_path
    ):
        # The length and the end are valid, and the decoded size is above the
        # budget, but a '=' is inside the data. Malformed base64 is a
        # protocol failure, whatever its size.
        out = tmp_path / "out.mcap"
        proc = subprocess.run(
            [str(sil_run), str(self.manifest(tmp_path, "QQ=QQUFBQUFBQUFB", 1)),
             "--max-step-inline-payload-bytes", "8", "-o", str(out)],
            capture_output=True, text=True, cwd=tmp_path,
        )

        assert proc.returncode == 1, proc.stderr
        report = json.loads(Path(f"{out}.failure.json").read_text())
        assert report["category"] == "protocol"
        assert "participant 'encoder' channel 'bytes': invalid base64" in (
            report["message"]
        )
