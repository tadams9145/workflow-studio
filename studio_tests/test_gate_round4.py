"""Unit regressions for the gate's fourth review. Every fixture is invented; no test reads the
real inventory or starts a process. scripts/gate_selftest.py runs the entry points.
"""

import json
from pathlib import Path

import pytest

from scripts import gate_support as gate

EXPECTED = {"repository": "studio", "branch": "refs/heads/main", "pipeline": "gate"}
A, B, C, HEAD = "a" * 40, "b" * 40, "c" * 40, "f" * 40
GUID = "3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f"


def _build(commit: str) -> dict[str, object]:
    return {
        "sourceVersion": commit,
        "sourceBranch": "refs/heads/main",
        "result": "succeeded",
        "repository": {"name": "studio"},
        "definition": {"name": "gate"},
    }


# A is older than B on main; both are ancestors of HEAD. C is on no line of HEAD's.
ORDER = {(A, B), (A, HEAD), (B, HEAD), (A, A), (B, B), (C, C)}


def _is_ancestor(older: str, newer: str) -> bool:
    return (older, newer) in ORDER


# --- 2. Accepted history by ancestry, over every page ------------------------------------------


def test_every_page_of_successful_builds_is_kept():
    pages = [
        {"count": 1, "value": [_build(A)]},
        {"count": 1, "value": [_build(B)]},
    ]

    record = gate.accepted_from_pages(pages, EXPECTED)

    assert record == {**EXPECTED, "result": "succeeded", "commits": [A, B]}


def test_an_older_build_that_finished_later_does_not_win():
    # The service lists builds by finish time: A finished after B, so A comes first.
    record = gate.accepted_from_pages([{"count": 2, "value": [_build(A), _build(B)]}], EXPECTED)

    chosen = gate.choose_accepted(
        HEAD, record, EXPECTED, is_ancestor=_is_ancestor, exists=lambda c: True
    )

    assert chosen == (B, "record")


def test_builds_off_the_line_of_head_are_ignored_and_none_left_refuses():
    record = gate.accepted_from_pages([{"count": 2, "value": [_build(C), _build(A)]}], EXPECTED)
    assert gate.choose_accepted(
        HEAD, record, EXPECTED, is_ancestor=_is_ancestor, exists=lambda c: True
    ) == (A, "record")

    only_off = gate.accepted_from_pages([{"count": 1, "value": [_build(C)]}], EXPECTED)
    with pytest.raises(gate.NoAcceptedHistory):
        gate.choose_accepted(
            HEAD, only_off, EXPECTED, is_ancestor=_is_ancestor, exists=lambda c: True
        )


def test_two_unordered_builds_are_not_guessed_between():
    record = {**EXPECTED, "result": "succeeded", "commits": [A, B]}

    with pytest.raises(gate.NoAcceptedHistory, match="ancestry"):
        gate.choose_accepted(
            HEAD,
            record,
            EXPECTED,
            is_ancestor=lambda older, newer: older == newer or newer == HEAD,
            exists=lambda c: True,
        )


def test_all_pages_empty_is_a_verified_empty_history_and_one_bad_page_is_not():
    empty = gate.accepted_from_pages([{"count": 0, "value": []}], EXPECTED)
    assert empty == {**EXPECTED, "history": "empty"}

    with pytest.raises(gate.NoAcceptedHistory):
        gate.accepted_from_pages([{"count": 0, "value": []}, {"value": "?"}], EXPECTED)


def test_a_build_from_another_branch_or_pipeline_in_the_answer_is_refused():
    stray = {**_build(B), "sourceBranch": "refs/heads/topic"}

    with pytest.raises(gate.NoAcceptedHistory):
        gate.accepted_from_pages([{"count": 2, "value": [_build(A), stray]}], EXPECTED)


# --- 3. Names are values too ---------------------------------------------------------------------


def test_a_value_in_a_path_name_is_found_and_reported_by_a_safe_location():
    values = {GUID: "guid", "fabrikamacr": "resource"}
    paths = [f"docs/{GUID}/notes.md", "deploy/fabrikamacr-pull.md", "docs/plain.md"]

    found = gate.tree_value_leaks(paths, lambda name: b"plain\n", values)

    assert found == [("deploy/ (a file name)", "resource"), ("docs/ (a folder name)", "guid")]
    assert GUID not in json.dumps(found) and "fabrikamacr" not in json.dumps(found)


def test_receipts_bind_folders_including_empty_ones(tmp_path):
    (tmp_path / "gate/empty").mkdir(parents=True)
    (tmp_path / "gate/run.log").write_text("synthetic\n", "utf-8")
    gate.write_receipt(tmp_path, tmp_path / gate.RECEIPT)

    rows = json.loads((tmp_path / gate.RECEIPT).read_text("utf-8"))
    assert {"path": "gate/empty", "kind": "folder"} in rows
    assert gate.receipt_problems(tmp_path) == []

    (tmp_path / "gate/late").mkdir()
    assert gate.receipt_problems(tmp_path) == ["a folder is not in the receipt"]
    (tmp_path / "gate/late").rmdir()
    (tmp_path / "gate/empty").rmdir()
    assert gate.receipt_problems(tmp_path) == ["a folder is missing from the copy"]


def _inventory(root: Path) -> Path:
    (root / "source-of-truth").mkdir(parents=True)
    (root / "source-of-truth/AZURE_INVENTORY.md").write_text(
        f"| Field | Value |\n| --- | --- |\n| Subscription | {GUID} |\n", "utf-8"
    )
    return root


def test_a_folder_named_with_a_value_is_not_cleared_and_not_named(tmp_path):
    root = _inventory(tmp_path / "repo")
    evidence = tmp_path / "evidence"
    (evidence / GUID).mkdir(parents=True)

    found = gate.evidence_value_leaks(evidence, root)

    assert found == [("(top) (a folder name)", "guid")]


def test_a_link_in_the_evidence_is_refused_before_anything_is_read(tmp_path):
    root = _inventory(tmp_path / "repo")
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "pointer.log").symlink_to(root / "source-of-truth/AZURE_INVENTORY.md")

    with pytest.raises(gate.Uncertified, match="link"):
        gate.evidence_value_leaks(evidence, root)
