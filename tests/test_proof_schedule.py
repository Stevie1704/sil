"""Which proof workflows run on a weekly schedule, read as text."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"

# Proofs that download pinned third-party artifacts at run time. A schedule
# shows when an upstream input moves, before an unrelated pull request fails.
EXTERNAL_DOWNLOADS = (
    "proof-esmini", "proof-public-workloads", "proof-libsafety",
    "proof-openacc-controller", "proof-fmi-ls-bus", "proof-osmp-importer",
    "proof-osmp-sensor", "proof-osmp-qualification", "proof-acc-fmi",
)
# They qualify host behavior, not external inputs.
HOST_QUALIFICATION = ("proof-capture-windows", "proof-host-scheduling")


def triggers(name: str) -> str:
    text = (WORKFLOWS / f"{name}.yml").read_text()
    return text.split("\non:\n", 1)[1].split("\n\n", 1)[0]


def test_proofs_with_external_downloads_run_weekly_on_one_day_at_spread_hours():
    crons = []
    for name in EXTERNAL_DOWNLOADS:
        on = triggers(name)
        assert "workflow_dispatch:" in on
        match = re.search(r"  schedule:\n    - cron: '(\d+) (\d+) \* \* (\d)'\n", on)
        assert match, name
        crons.append(tuple(int(field) for field in match.groups()))
    assert len({weekday for _, _, weekday in crons}) == 1
    assert len({hour for _, hour, _ in crons}) == len(crons)


def test_host_qualification_proofs_are_not_scheduled_and_say_why():
    for name in HOST_QUALIFICATION:
        text = (WORKFLOWS / f"{name}.yml").read_text()
        assert "schedule:" not in text
        assert "host behavior, not external inputs" in text.split("\non:\n", 1)[0]
