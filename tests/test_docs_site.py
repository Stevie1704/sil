"""Staging of the documentation site from the canonical Markdown (#401)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from conftest import load_module

ROOT = Path(__file__).resolve().parents[1]
docs_site = load_module("docs_site", ROOT / "tools" / "docs_site.py")

REVISION = "0123456789abcdef0123456789abcdef01234567"
BLOB = f"https://github.com/Stevie1704/sil/blob/{REVISION}"
TREE = f"https://github.com/Stevie1704/sil/tree/{REVISION}"


def _checkout(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _staged(tmp_path: Path, files: dict[str, str]) -> Path:
    root = _checkout(tmp_path / "repo", {"site/index.md": "# Home\n", **files})
    out = tmp_path / "out"
    docs_site.stage(root, out, REVISION)
    return out


def test_a_link_between_published_pages_stays_relative(tmp_path: Path):
    out = _staged(tmp_path, {
        "docs/fmi.md": "See [running](running.md#run-contract).\n",
        "docs/running.md": "# Running\n",
    })

    assert (out / "docs" / "fmi.md").read_text() == (
        "See [running](running.md#run-contract).\n")


def test_a_link_to_an_unpublished_file_points_at_the_source_revision(tmp_path: Path):
    out = _staged(tmp_path, {
        "docs/running.md": "The [ABI](../include/sil/participant.h#L3).\n",
        "include/sil/participant.h": "",
    })

    assert (out / "docs" / "running.md").read_text() == (
        f"The [ABI]({BLOB}/include/sil/participant.h#L3).\n")


def test_a_link_to_a_missing_target_fails_the_stage(tmp_path: Path):
    with pytest.raises(docs_site.SiteError,
                       match=r"docs/fmi\.md: link 'gone\.md' names no file"):
        _staged(tmp_path, {"docs/fmi.md": "See [gone](gone.md).\n"})


def test_the_landing_page_links_from_the_site_root(tmp_path: Path):
    out = _staged(tmp_path, {
        "site/index.md": "[Support](../SUPPORT.md#scope), [FMI](../docs/fmi.md)\n",
        "SUPPORT.md": "# Support\n",
        "docs/fmi.md": "[Glossary](../GLOSSARY.md)\n",
        "GLOSSARY.md": "# Glossary\n",
    })

    assert (out / "index.md").read_text() == (
        "[Support](SUPPORT.md#scope), [FMI](docs/fmi.md)\n")
    assert (out / "docs" / "fmi.md").read_text() == "[Glossary](../GLOSSARY.md)\n"
    assert not (out / "site").exists()


@pytest.mark.parametrize("page", ["docs/proposals/x.md", "docs/research/x.md"])
def test_prospective_material_says_so_below_its_title(tmp_path: Path, page: str):
    out = _staged(tmp_path, {page: "# Idea\n\nBody.\n"})

    title, notice, body = (out / page).read_text().split("\n\n", 2)
    assert title == "# Idea"
    assert notice.startswith('!!! warning "Prospective material"\n')
    assert "not implemented or supported behavior" in notice
    assert body == "Body.\n"


def test_agent_instructions_and_their_directory_link_stay_on_github(tmp_path: Path):
    out = _staged(tmp_path, {
        "docs/README.md": "[Agents](agents/)\n",
        "docs/agents/traps.md": "# Traps\n",
    })

    assert not (out / "docs" / "agents").exists()
    assert (out / "docs" / "README.md").read_text() == f"[Agents]({TREE}/docs/agents/)\n"


def test_a_code_block_keeps_its_text(tmp_path: Path):
    sample = "```text\nthe [x](missing.md) of a sample\n```\n"
    out = _staged(tmp_path, {"docs/fmi.md": f"{sample}[ABI](../include/a.h)\n",
                             "include/a.h": ""})

    assert (out / "docs" / "fmi.md").read_text() == (
        f"{sample}[ABI]({BLOB}/include/a.h)\n")


# Links that GitHub renders with anchors: every anchor must name a heading.
LINKING_PAGES = [*sorted((ROOT / "docs").rglob("*.md")),
                 ROOT / "README.md", ROOT / "SUPPORT.md", ROOT / "DESIGN.md"]
FENCE = re.compile(r"^\s*(```|~~~)")
# An inline link `[x](page.md#a)` or `[x](page.md#a "title")`, and a
# reference definition `[x]: page.md#a "title"`. MkDocs renders all of them.
INLINE_ANCHOR_LINK = re.compile(
    r"\]\(\s*<?([^)\s#:<>]*\.md)?#([^)\s>]+)>?(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
REFERENCE_ANCHOR_LINK = re.compile(
    r"^ {0,3}\[[^\]]+\]:\s*<?([^\s#:<>]*\.md)?#([^\s>]+)>?")

# Every heading anchor of `running.md` at 6dfcee8 (origin/main before the
# split, #447). Release notes and external bookmarks keep them, so they stay
# valid after the split.
OLD_RUNNING_ANCHORS = [
    "benchmark-repeated-runs", "bounded-subscriber-routes", "cost",
    "declare-a-record-mode", "failure-report",
    "how-a-recording-stores-each-mode", "html-reports",
    "managed-platform-example", "measure-a-run",
    "migrate-from-schema-version-1",
    "platform-responsibility-in-external-mode", "process-participant-command",
    "process-participant-descendants", "profile-a-run", "profiling-tools",
    "provenance-mode", "provenance-side-car", "reading-a-recording",
    "record-modes", "record-modes-and-the-determinism-check",
    "recording-digest", "run-contract", "running-simulations",
    "schema-version-2", "shared-memory-channel-transport", "source-scopes",
    "start-a-participant", "thread-creation-diagnostics",
    "validate-a-manifest", "virtual-clock-shim-for-opaque-posix-vecus",
    "what-each-tool-does-with-a-digest-or-off-channel",
    "what-the-measurements-mean",
]


def _anchor_links(line: str) -> list[tuple[str, str]]:
    """The (target, anchor) pairs of the anchor links in one prose line."""
    return (INLINE_ANCHOR_LINK.findall(line)
            + REFERENCE_ANCHOR_LINK.findall(line))


def _prose_lines(path: Path) -> list[str]:
    """The lines of `path` outside fenced code blocks."""
    lines, fenced = [], False
    for line in path.read_text().splitlines():
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            lines.append(line)
    return lines


def _anchors(path: Path) -> set[str]:
    """The heading anchors of `path`, as GitHub or MkDocs make them."""
    anchors: set[str] = set()
    seen: tuple[dict[str, int], dict[str, int]] = ({}, {})
    for line in _prose_lines(path):
        heading = re.match(r"#{1,6}\s+(.+?)\s*#*\s*$", line)
        if not heading:
            continue
        text = re.sub(r"[^\w\- ]", "", heading.group(1).lower()).strip()
        # GitHub keeps each space as a hyphen; MkDocs merges hyphen runs.
        for counts, slug in zip(seen, (text.replace(" ", "-"),
                                       re.sub(r"[-\s]+", "-", text))):
            n = counts.get(slug, 0)
            counts[slug] = n + 1
            anchors.add(f"{slug}-{n}" if n else slug)
    return anchors


def test_every_anchor_link_names_a_heading_of_its_target():
    broken = []
    for page in LINKING_PAGES:
        for line in _prose_lines(page):
            for target, anchor in _anchor_links(line):
                file = (page.parent / target).resolve() if target else page
                if not file.is_file() or anchor not in _anchors(file):
                    broken.append(f"{page.relative_to(ROOT)}: {target}#{anchor}")
    assert broken == []


@pytest.mark.parametrize("line, links", [
    ("[a](x.md#one)", [("x.md", "one")]),
    ("[a](#one)", [("", "one")]),
    ('[a](x.md#one "Title")', [("x.md", "one")]),
    ("[a](x.md#one 'Title')", [("x.md", "one")]),
    ("[a](x.md#one (Title))", [("x.md", "one")]),
    ("[a](<x.md#one>)", [("x.md", "one")]),
    ("[a]: x.md#one", [("x.md", "one")]),
    ('[a]: x.md#one "Title"', [("x.md", "one")]),
    ("   [a]: <#one>", [("", "one")]),
    ("[a](https://example.com/x.md#one)", []),
    ("[a](x.md)", []),
])
def test_the_matcher_finds_every_rendered_anchor_link(line, links):
    assert _anchor_links(line) == links


@pytest.mark.parametrize("anchor", OLD_RUNNING_ANCHORS)
def test_an_old_running_anchor_still_resolves(anchor: str):
    assert anchor in _anchors(ROOT / "docs" / "running.md")
