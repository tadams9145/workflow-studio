"""The page that says how to run the gate names files that exist and parts the gate has."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs/reference/running-the-gate.md"
GATE = ROOT / "scripts/gate.sh"
# Lane 6B's files. Until they are in this tree, the page cannot be checked against them.
LANE_6B = ("scripts/gate", "azure-pipelines.yml")


def text() -> str:
    return PAGE.read_text(encoding="utf-8")


def named_files() -> list[str]:
    return sorted(set(re.findall(r"`((?:scripts|studio_tests|docs)/[A-Za-z0-9_./-]+)`", text())))


def test_every_file_the_page_names_exists() -> None:
    wanted = named_files()
    assert "scripts/gate.sh" in wanted
    if not GATE.is_file():
        wanted = [name for name in wanted if not name.startswith(LANE_6B)]
    assert [name for name in wanted if not (ROOT / name).is_file()] == []


def test_the_page_names_the_pipeline_file_and_says_it_has_not_run() -> None:
    page = " ".join(text().split())
    assert "`azure-pipelines.yml`" in page
    assert "has not run" in page


def test_the_page_counts_the_browser_files_as_the_gate_does() -> None:
    if not GATE.is_file():
        return
    script = GATE.read_text(encoding="utf-8")
    checks = re.search(r"BROWSER_CHECKS=\((.*?)\)", script, flags=re.DOTALL)
    assert checks
    assert len(checks.group(1).split()) == 14
    assert "18 `*.browser.mjs` files" in text()
    assert "14 browser checks" in text()


def test_every_part_the_page_lists_is_a_part_the_gate_runs() -> None:
    if not GATE.is_file():
        return
    script = GATE.read_text(encoding="utf-8")
    listed = {
        part.strip("`")
        for row in text().splitlines()
        if row.startswith("| `")
        for part in re.split(r",\s*", row.split("|")[1].strip())
    }
    for part in listed:
        base = part.split("<")[0].rstrip("-")
        assert re.search(rf"(?:step|need)\s+\"?{re.escape(base)}", script), part
