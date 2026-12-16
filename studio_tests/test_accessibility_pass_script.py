"""The written keyboard and screen-reader script names the routes and controls the screens have.

It does not run the views, which have their own browser tests. It holds the script to the view
contract and to the interface source, and it refuses a script that claims a pass nobody recorded.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = (ROOT / "docs/reference/accessibility-pass-script.md").read_text(encoding="utf-8")
SCRIPT = " ".join(RAW.split())
CONTRACT = (ROOT / "studio-ui/src/views/view-contract.ts").read_text(encoding="utf-8")


def source() -> str:
    paths = [*(ROOT / "studio-ui/src").rglob("*.ts*")]
    return " ".join("\n".join(path.read_text(encoding="utf-8") for path in paths).split())


def declared_views() -> list[tuple[str, str]]:
    return re.findall(r'label: "([^"]+)", module: "[^"]+", hash: "(#/[a-z]*)"', CONTRACT)


def test_the_script_covers_exactly_the_seven_declared_routes_with_their_addresses() -> None:
    views = declared_views()
    assert [label for label, _ in views] == [
        "Builder",
        "Run history",
        "Review inbox",
        "API & SDK",
        "Releases",
        "Audit record",
        "Access",
    ]
    for number, (label, address) in enumerate(views, start=1):
        assert f"### {number}. {label} (`{address}`)" in RAW, label
        assert f"`{address}`" in SCRIPT


def test_who_sees_which_route_is_the_view_contracts_rights() -> None:
    assert (
        'label: "Releases"' in CONTRACT
        and 'rights: ["activate", "manage_releases", "publish"]' in CONTRACT
    )
    assert 'rights: ["read_audit"]' in CONTRACT and 'rights: ["manage_releases"]' in CONTRACT
    from workflow_studio_server.roles import RIGHTS

    releases = {"activate", "manage_releases", "publish"}
    sees = {role for role, rights in RIGHTS.items() if releases & set(rights)}
    assert {"developer", "analyst", "release-owner"} <= sees
    assert not sees & {"rule-owner", "requester", "reviewer"}
    assert [role for role, rights in RIGHTS.items() if "read_audit" in rights][:1] != []
    assert "read_audit" in RIGHTS["release-owner"] and "manage_releases" in RIGHTS["release-owner"]
    for role in ("developer", "analyst", "rule-owner", "requester", "reviewer"):
        assert "manage_releases" not in RIGHTS[role] and "read_audit" not in RIGHTS[role]
    assert "| Release owner | yes | yes | yes | yes | yes | yes | yes |" in SCRIPT


def test_every_control_and_message_the_script_names_is_on_a_screen() -> None:
    text = source()
    bold = set(re.findall(r"\*\*(.+?)\*\*", RAW))
    # Bold also marks a lead-in or a mark of this script that is not a screen's word.
    not_screens = {
        "No pass has been recorded.",
        "SR",
        "Tab",
        "Shift+Tab",
        "Enter",
        "Space",
        "Esc",
        "Every route: the same checks",
        "Reach it by keyboard.",
        "Where focus is.",
        "Headings (SR).",
        "Landmarks (SR).",
        "Every control has a name (SR).",
        "Status and errors (SR).",
        "Zoom and width.",
        "Action to try:",
        "Action to try (Release owner):",
        "Workspace views",
        "Pricing builder",
        "Supplier and sales movers builders",
        "Reading must not take focus.",
        "No full pass has been recorded.",
    }
    assert sorted(label for label in bold - not_screens if label not in text) == []
    for words in (
        "Workspace views",
        "Enter a reason before recording a decision.",
        "Remove ${grant.type_id} scope from ${grant.subject}",
        "Search API endpoints",
        "Browse and search API endpoints",
        "Verify chain",
        "Loading runs…",
        "No runs in this list",
    ):
        assert words in text, words


def test_the_script_claims_no_pass_and_leaves_its_result_table_empty() -> None:
    assert "**No full pass has been recorded.**" in SCRIPT
    assert "Until then PC-26's hand pass is not done." in SCRIPT
    table = RAW.split("## Result record", 1)[1]
    rows = [
        line
        for line in table.splitlines()
        if line.startswith("| ") and "Date" not in line and "---" not in line
    ]
    assert len(rows) == 7
    for row in rows:
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        assert cells[0] == "" and cells[1] == "" and all(cell == "" for cell in cells[4:]), row
    for forbidden in (
        "passed with",
        "all routes pass",
        "verified with VoiceOver",
        "verified with NVDA",
    ):
        assert forbidden not in SCRIPT


def test_the_script_leaves_the_automated_checks_to_the_gate_and_names_no_code() -> None:
    assert "[the gate](running-the-gate.md)" in RAW
    assert "This script does not repeat them." in SCRIPT
    assert "/Users/" not in RAW
    assert not re.search(r"access code[^.]*[:=]\s*\S{12,}", RAW)


def test_the_remove_button_name_the_script_quotes_is_the_one_the_access_view_builds() -> None:
    assert "`Remove pricing-review scope from developer`" in SCRIPT
    assert "`Remove ${grant.type_id} scope from ${grant.subject}`" in source()


def test_the_builder_control_names_are_the_ones_the_builders_build() -> None:
    text = source()
    # Pricing: the view toggle and the block list.
    for words in (
        'aria-label="Builder view"',
        "aria-pressed={!showList}",
        "aria-pressed={showList}",
        "Block list",
        "Add {entry.label}",
        "Blocks on the canvas",
        "Connect this block",
        "Connections from this block",
        "`Remove connection to ${name(edge.target)}`",
        "blockListHeading.current?.focus()",
    ):
        assert words in text, words
    # Typed builders: the group, its heading, the target box, the way-out box, and the focus.
    for words in (
        "`Connections from ${label}`",
        "Leads to",
        "Connect {label} to",
        "Choose a block",
        "Way out",
        "Remove connection to {to}",
        "restoreFocus.current = true;",
    ):
        assert words in text, words
    for quoted in (
        "`Connections from Read the supplier registry`",
        "`Remove connection to Choose a review route`",
        "`Connect Read the supplier registry to`",
        "`Connections from this block`",
    ):
        assert quoted in SCRIPT, quoted
    # The names a tester is shown are the pack's own block labels.
    pack = (
        ROOT
        / "packages/workflow-studio-server/src/workflow_studio_server/packs/supplier_onboarding.py"
    ).read_text(encoding="utf-8")
    assert 'label="Read the supplier registry"' in pack and 'label="Choose a review route"' in pack


def test_the_guides_no_longer_call_list_based_building_future_work() -> None:
    guide = " ".join((ROOT / "docs/guides/analyst-guide.md").read_text(encoding="utf-8").split())
    for stale in (
        "A keyboard-only way to build, through a list of blocks and connections (lane 10A)",
        "Keyboard-only building through a list of blocks | Lane 10A",
        "adding, connecting and removing blocks in the supplier review's builder",
        "(lane 6D). A keyboard",
    ):
        assert stale not in guide, stale
    assert "**Block list**" in guide and "**Blocks on the canvas**" in guide
    assert "a person's own results are not recorded yet (PC-26)" in guide
    assert "docs/reference/accessibility-pass-script.md" in guide
    tester = " ".join((ROOT / "docs/reference/tester-guide.md").read_text(encoding="utf-8").split())
    assert "If your assigned build offers connection editing" not in tester
    assert "**Block list** under **Builder view**" in tester
    # The blank result table of the script is untouched by any of this.
    table = SCRIPT.split("## Result record", 1)[1]
    assert "Until then PC-26's hand pass is not done." in table


def test_the_navigation_behaviour_the_script_describes_is_what_the_shell_builds() -> None:
    text = source()
    for words in (
        "Skip to main content",
        'href="#studio-main"',
        'id="studio-main"',
        "tabIndex={-1}",
        'aria-label={current?.label ?? "Workspace"}',
        "focusWorkspace(true)",
        "focusWorkspace(false)",
        "Your role cannot read the audit record.",
        "Only a release owner manages scopes, calling applications and blocks.",
    ):
        assert words in text, words
    for sentence in (
        "Focus lands on a link named **Skip to main content**",
        "The address in the browser bar does not change.",
        "focus is on the page title, the one level-1 heading",
        "**Reading must not take focus.**",
        "Focus stays in **Actor** and the letters you typed are still there.",
        '`#/audit` says "Your role cannot read the audit record."',
        '`#/access` says "Only a release owner manages scopes, calling applications and blocks."',
    ):
        assert sentence in SCRIPT, sentence


def test_the_old_baseline_is_dated_and_marked_as_past_and_nothing_claims_speech() -> None:
    assert "## Recorded at the base before the navigation fix (11 December 2026, `acb08c8`)" in RAW
    assert "They no longer describe the current screens." in SCRIPT
    assert "does not say what any screen reader says" in SCRIPT
    stale = (
        "focus stays on that button, in every route",
        'There is no "skip to main content" link',
    )
    current = RAW.split("## Observed with the shared navigation fix", 1)[1].split(
        "## Recorded at the base", 1
    )[0]
    for sentence in stale:
        assert sentence not in current and sentence not in RAW.split("## Every route", 1)[0]
    for claim in ("VoiceOver reads", "NVDA reads", "was announced as", "the screen reader said"):
        assert claim not in SCRIPT, claim


def test_the_orca_evidence_is_scoped_dated_and_does_not_stand_in_for_the_blank_table() -> None:
    section = SCRIPT.split("## Screen-reader evidence so far", 1)[1].split("## Result record", 1)[0]
    for sentence in (
        "It is **scoped** evidence from one tool, and it is not a pass",
        "Orca 48.1 was used on 11 December 2026",
        "The main run was on the Studio at `2087cd6`",
        "so each row says which revision it was seen on",
        "nothing here says the Studio meets WCAG",
        "heard in 1 of 3 trials by the release owner at `274a173`",
        "in 3 of 3 by an independent tester at `4b9241f4`",
        "Choosing a workflow worked.",
        "The same version facts are also spoken when the workflow's button takes focus",
        "Access was seen at `4a9c1bec`. Releases was seen at `4b9241f4`, with no release data read.",
        "`4b9241f4` has the same interface and server source as `ea78721`",
        "Access was not part of this walk",
        "on the same six routes",
        "The pricing Builder release panel overflowed in this run",
        "Pricing release panel reflow, at `1df0e58`",
        "390 and 320 CSS pixels with long, persisted synthetic case names",
        "At 320 pixels, **Passed** can wrap under **Result** without clipping",
        "Changed source values in a pricing version 2 packet, at `7cf242a`",
        "Orca dispatched the focused **Source evidence changed** heading and its before and current values once",
        "**Approving** followed the changed values by 14 ms",
        "The generic refusal was visible and silent in this capture",
        "The speech log records dispatch. Read the table to verify both values",
        "Superseded pricing approval replay, at `5cc6845`",
        "Speech Dispatcher recorded both messages completing in order with audio captured at a null sink",
        "Human listening remains in the result record below",
        "Heading order and the length of what a chooser reads out were reported as minor observations",
        "What is still for a person: every route and role in the script above",
    ):
        assert sentence in section, sentence
    # The evidence is not the human result table, which stays blank.
    table = RAW.split("## Result record", 1)[1]
    assert "Orca" not in table.split("A route passes only when")[0]
    # No claim of a full pass, of conformance, or of what a screen reader said beyond the record.
    for claim in ("WCAG 2.1 AA pass", "conforms to WCAG", "fully accessible", "passed the screen"):
        assert claim not in SCRIPT, claim
    # A temporary evidence location never ships.
    assert "/tmp/" not in RAW and "evidence-2087cd6" not in RAW
    # Nothing says how far main has moved, which stops being true as soon as it moves.
    assert "commits later" not in SCRIPT and "is now `ea78721`" not in SCRIPT
    assert "Not run again with Orca" not in SCRIPT and "were not run again" not in SCRIPT
    assert "Choosing a version succeeded" not in SCRIPT


def test_the_requesters_direct_releases_page_is_described_as_it_is_on_main() -> None:
    text = source()
    assert "Your role cannot manage releases." in text
    assert (
        'The Requester\'s `#/releases` shows its page title and the message "Your role cannot manage releases."'
        in SCRIPT
    )
    current = SCRIPT.split("## Observed with the shared navigation fix", 1)[1].split(
        "## Recorded at the base", 1
    )[0]
    assert "whether a version row appears there was not looked at" not in current


def test_the_tester_guide_points_to_the_script_and_names_the_known_limits() -> None:
    tester = " ".join((ROOT / "docs/reference/tester-guide.md").read_text(encoding="utf-8").split())
    assert "## If you use a keyboard or screen reader" in tester
    assert "docs/reference/accessibility-pass-script.md" in tester
    assert "One scoped Orca run has been recorded and a person's own full pass has not" in tester
    assert "was not always heard" in tester
    assert "at `7cf242a`, **Approving** followed the changed values by 14 ms" in tester
    assert "At `5cc6845`, Orca completed the unsaved approval" in tester
    assert "Speech Dispatcher and a null audio sink recorded completion" in tester
    assert "Read the **Changed source values** table to verify both values" in tester
    assert "panel fit at 390 and 320 CSS pixels" in tester
