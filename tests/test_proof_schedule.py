"""Which proof workflows run on a weekly schedule, read as text."""

from __future__ import annotations

import re
from workflow_text import WORKFLOWS_DIR

# Proofs that download pinned third-party artifacts at run time. A schedule
# shows when an upstream input moves, before an unrelated pull request fails.
EXTERNAL_DOWNLOADS = (
    "proof-esmini", "proof-public-workloads", "proof-libsafety",
    "proof-openacc-controller", "proof-fmi-ls-bus", "proof-osmp-importer",
    "proof-osmp-sensor", "proof-osmp-qualification", "proof-acc-fmi",
)
# They qualify host behavior, not external inputs.
HOST_QUALIFICATION = ("proof-capture-windows", "proof-host-scheduling")


def split_at_triggers(name: str) -> tuple[str, str]:
    """The text of the workflow `name` before `on:`, and from its triggers on."""
    text = (WORKFLOWS_DIR / f"{name}.yml").read_text()
    head, rest = text.split("\non:\n", 1)
    return head, rest


def test_proofs_with_external_downloads_run_weekly_on_one_day_at_spread_hours():
    crons = []
    for name in EXTERNAL_DOWNLOADS:
        on = split_at_triggers(name)[1].split("\n\n", 1)[0]
        assert "workflow_dispatch:" in on
        match = re.search(r"  schedule:\n    - cron: '(\d+) (\d+) \* \* (\d)'\n", on)
        assert match, name
        crons.append(tuple(int(field) for field in match.groups()))
    assert len({weekday for _, _, weekday in crons}) == 1
    assert len({hour for _, hour, _ in crons}) == len(crons)


def test_host_qualification_proofs_are_not_scheduled_and_say_why():
    for name in HOST_QUALIFICATION:
        head, rest = split_at_triggers(name)
        assert "schedule:" not in rest
        assert "host behavior, not external inputs" in head
