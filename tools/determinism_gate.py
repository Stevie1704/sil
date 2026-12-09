#!/usr/bin/env python3
"""Determinism gate over the reference manifests of the examples it lists.

The milestone exit criterion is that a Run recorded twice produces a
bit-identical MCAP. For each manifest below, the gate calls `sil.check`.
`sil.check` records the Run twice and compares the two Recordings byte for byte.

Checked by this gate, in order:

- The ACC example (`sil.examples.acc`), in two variants: the base Manifest and
  the one with delayed sensing.
- `examples/fmu`: the FMU import example.
- `examples/csv`: the CSV replay example.
- `examples/fmu-replay`: the recorded-data FMU example.
- `examples/library`: the shared-library example, its replay window, and its
  port binding (`gap_monitor`).
- `examples/adas-reference`: the Native ADAS reference application.

Not checked by this gate:

- The reference pipeline in `tests/test_determinism.py`. Its two-Run test is
  `test_two_runs_are_bit_identical[full_pipeline]`.
- `examples/fmu-numeric`. `tests/test_example_fmu_numeric.py::test_authored_twice_and_run_twice_it_is_the_same_run`
  compares two Runs.
- `examples/fmu-array`. `tests/test_fmi_arrays.py::TestRecordedInputRun::test_each_manifest_records_identical_bytes_twice`
  compares two Runs.
- `examples/fmu-coupling`. `tests/test_fmu_coupling.py::TestRun::test_a_delayed_feedback_loop_runs_as_its_plan_states`
  compares two Runs of `feedback.json`. The ACC multi-rate proof
  (`proofs/acc-fmi/multirate-bundle.sh`) also compares two Runs of each of its
  seven Rows. That proof runs in CI on Linux x86-64 only.

Run from the repository root with `python/src` on PYTHONPATH. The gate reads
`build/sil-run` and the example libraries in `build/`.
"""

import importlib.util
from pathlib import Path

from sil.check import check
from sil.csv_recording import convert
from sil.fmi.authoring import author
from sil.manifest import ManifestRef
from sil.replay_window import prepare


def load(name: str, path: str):
    """Load an example manifest by path so its source-relative imports work."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    build = Path("build")
    from sil.examples.acc import manifest as acc

    fmu = load("fmu_manifest", "examples/fmu/manifest.py")
    csv_replay = load("csv_manifest", "examples/csv/manifest.py")
    signals = build / "signals.mcap"
    convert("examples/csv/mapping.json", "examples/csv/signals.csv", signals)
    packaging = load("fmu_replay_package", "examples/fmu-replay/package.py")
    fmu_replay = build / "fmu-replay.json"
    fmu_recorded = build / "fmu-recorded.mcap"
    convert("examples/fmu-replay/mapping.json",
            "examples/fmu-replay/recorded.csv", fmu_recorded)
    receipt = author(
        "examples/fmu-replay/authoring.json",
        packaging.package(build / "EgoMotion.so", build / "EgoMotion.fmu"),
        fmu_recorded, fmu_replay,
    )
    library = load("library_manifest", "examples/library/manifest.py")
    library_signals = build / "library-signals.mcap"
    convert("examples/library/mapping.json", "examples/library/signals.csv",
            library_signals)
    library_history = build / "library-history.mcap"
    convert("examples/library/mapping.json", "examples/library/history.csv",
            library_history)
    library_window = build / "library-window.mcap"
    window = prepare("examples/library/window.json", library_history,
                     library_window)
    gap = load("gap_manifest", "examples/library/gap_manifest.py")
    gap_signals = build / "gap-signals.mcap"
    convert("examples/library/gap_mapping.json",
            "examples/library/gap_signals.csv", gap_signals)
    adas_prepare = load("adas_prepare", "examples/adas-reference/prepare.py")
    adas = load("adas_manifest", "examples/adas-reference/manifest.py")
    adas_inputs = build / "adas-reference-inputs"
    adas_prepare.prepare(adas_inputs)
    references = [
        acc.acc_manifest().write(build / "acc.json"),
        acc.acc_manifest(delayed_sensing=True).write(build / "acc-delayed.json"),
        fmu.fmu_manifest().write(build / "fmu.json"),
        csv_replay.csv_replay_manifest(signals).write(build / "csv-replay.json"),
        ManifestRef(fmu_replay, receipt["manifest"]["sha256"]),
        library.library_manifest(
            library_signals, build / "speed_filter.so",
        ).write(build / "library.json"),
        library.library_manifest(
            library_window, build / "speed_filter.so",
            duration_ns=window["duration_ns"],
        ).write(build / "library-window.json"),
        gap.gap_monitor_manifest(
            gap_signals, build / "gap_monitor.so",
        ).write(build / "gap.json"),
        adas.reference_manifest(
            adas_inputs, build / "adas_reference.so",
        ).write(build / "adas-reference.json"),
    ]
    for reference in references:
        code = check(build / "sil-run", reference.path)
        if code:
            return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
