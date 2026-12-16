"""The links the Studio's screens carry to the guides land on pages the build produces."""

from __future__ import annotations

import re
from pathlib import Path

from scripts import build_guides

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "studio-ui/src/guide-links.ts").read_text(encoding="utf-8")


def hrefs() -> list[str]:
    directory = re.search(r'guidesDirectory = "([^"]+)"', SOURCE)
    assert directory
    found = re.findall(r"href: `\$\{guidesDirectory\}/([^`]+)`", SOURCE)
    assert found
    return [f"{directory.group(1)}/{name}" for name in found]


def test_every_in_app_link_names_a_page_the_build_produces() -> None:
    pages = build_guides.documents()
    for href in hrefs() + [re.search(r"guidesIndex = `[^`]*/([^`]+)`", SOURCE).group(1)]:
        assert href.rsplit("/", 1)[-1] in pages, href


def test_the_screens_reach_the_guides_only_through_the_link_table() -> None:
    # A link written out by hand in a screen would escape the checks above.
    for path in (ROOT / "studio-ui/src").glob("*.tsx"):
        if path.name == "GuideLinks.tsx":
            continue
        assert "/guides/" not in path.read_text(encoding="utf-8"), path.name


def test_the_link_component_is_mounted_where_analysts_and_developers_look() -> None:
    reference = (ROOT / "studio-ui/src/ApiReference.tsx").read_text(encoding="utf-8")
    dialog = (ROOT / "studio-ui/src/NewWorkflowDialog.tsx").read_text(encoding="utf-8")
    assert "<GuideLinks" in reference
    assert '<GuideHint guide="analyst"' in dialog
