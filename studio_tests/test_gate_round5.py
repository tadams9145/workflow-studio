"""Unit regressions for the gate's fifth review. Every fixture is invented; no test reads the
real inventory or starts a process. scripts/gate_selftest.py runs the entry points.
"""

import json
import os
import stat
from pathlib import Path

import pytest

from scripts import gate_support as gate

GUID = "3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f"
VALUES = {GUID: "guid", "fabrikamacr": "resource"}
SHA = "0" * 40


def _entry(path: str, mode: str = "100644", kind: str = "blob") -> str:
    return f"{mode} {kind} {SHA}\t{path}"


# --- 1. Every name in a tree, before any blob ----------------------------------------------------


def test_folder_link_and_target_names_are_cleared_and_reported_safely():
    entries = [
        _entry("docs", "040000", "tree"),
        _entry(f"docs/{GUID}", "040000", "tree"),
        _entry(f"docs/{GUID}/notes.md"),
        _entry("deploy/fabrikamacr-link", "120000"),
        _entry("deploy/plain-link", "120000"),
        _entry("deploy/raw-link", "120000"),
        _entry("packages/server/src/server", "120000"),
        _entry("docs/plain.md"),
    ]
    links = {
        "deploy/fabrikamacr-link": "../docs/plain.md",
        "deploy/plain-link": f"../docs/{GUID}/notes.md",
        "deploy/raw-link": f"./{GUID}/../../docs/plain.md",
        "packages/server/src/server": "../../../server",
    }

    found = gate.tree_name_leaks(entries, links, VALUES)

    assert found == [
        ("deploy/ (a file name)", "resource"),
        ("deploy/ (a link target)", "guid"),
        ("deploy/ (a link target)", "guid"),
        ("docs/ (a folder name)", "guid"),
    ]
    assert not any(GUID in place or "fabrikamacr" in place for place, _ in found)


def test_the_supported_internal_link_and_ordinary_names_pass():
    entries = [
        _entry("packages/server/src/server", "120000"),
        _entry("server/__init__.py"),
    ]
    links = {"packages/server/src/server": "../../../server"}

    assert gate.tree_name_leaks(entries, links, VALUES) == []


# --- 2. Rejected evidence is removed, by its real path --------------------------------------------


def _inventory(root: Path) -> Path:
    (root / "source-of-truth").mkdir(parents=True)
    (root / "source-of-truth/AZURE_INVENTORY.md").write_text(
        f"| Field | Value |\n| --- | --- |\n| Subscription | {GUID} |\n| Registry | fabrikamacr |\n",
        "utf-8",
    )
    return root


def _evidence(base: Path) -> Path:
    evidence = base / "evidence"
    (evidence / f"nested/{GUID}/deeper").mkdir(parents=True)
    (evidence / f"nested/{GUID}/deeper/run.log").write_text("synthetic\n", "utf-8")
    (evidence / "empty-fabrikamacr").mkdir()
    (evidence / f"{GUID}.txt").write_text("synthetic\n", "utf-8")
    (evidence / "content.log").write_text(f"connected to {GUID}\n", "utf-8")
    (evidence / "keep.log").write_text("synthetic\n", "utf-8")
    (evidence / "keep").mkdir()
    return evidence


def test_rejected_files_and_folders_are_removed_and_the_rest_kept(tmp_path):
    root = _inventory(tmp_path / "repo")
    evidence = _evidence(tmp_path)

    report = gate.remove_rejected_evidence(evidence, root)

    left = sorted(p.relative_to(evidence).as_posix() for p in evidence.rglob("*"))
    assert left == ["keep", "keep.log", "nested"]
    assert report.removed == 4 and report.failed == 0
    assert not any(GUID in line or "fabrikamacr" in line for line in report.lines)
    assert gate.evidence_value_leaks(evidence, root) == []


def test_a_removal_that_fails_is_not_reported_as_deleted(tmp_path):
    root = _inventory(tmp_path / "repo")
    evidence = tmp_path / "evidence"
    (evidence / "locked").mkdir(parents=True)
    (evidence / "locked" / f"{GUID}.txt").write_text("synthetic\n", "utf-8")
    (evidence / "locked").chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        report = gate.remove_rejected_evidence(evidence, root)
    finally:
        (evidence / "locked").chmod(stat.S_IRWXU)

    assert report.failed == 1 and report.removed == 0
    assert not any("deleted" in line.lower() for line in report.lines)
    assert (evidence / "locked" / f"{GUID}.txt").exists()


def test_a_link_in_the_evidence_is_refused_and_nothing_is_removed(tmp_path):
    root = _inventory(tmp_path / "repo")
    evidence = _evidence(tmp_path)
    outside = tmp_path / "outside.log"
    outside.write_text("unrelated\n", "utf-8")
    os.symlink(outside, evidence / "pointer.log")

    with pytest.raises(gate.Uncertified):
        gate.remove_rejected_evidence(evidence, root)
    assert outside.exists() and (evidence / f"{GUID}.txt").exists()


# --- 3. Baselines may only shrink along first-parent history --------------------------------------


def _baseline(count: int | None) -> bytes | None:
    if count is None:
        return None
    rows = [{"file": "a.py", "rule": "E402", "count": count}] if count else []
    return json.dumps({"ruff-lint": rows, "ruff-format": [], "mypy": []}).encode()


def test_a_regrowth_after_an_in_flight_shrink_is_refused():
    # Accepted X at 2; S shrank to 1 and its build has not finished; N regrows to 2.
    chain = [("x" * 40, _baseline(2)), ("s" * 40, _baseline(1)), ("n" * 40, _baseline(2))]

    problems = gate.chain_problems(chain)

    assert problems == ["ruff-lint: a kept finding grew from 1 to 2 at nnnnnnnnnnnn"]


def test_a_steady_or_shrinking_chain_passes_and_a_dropped_baseline_does_not():
    assert gate.chain_problems([("x" * 40, _baseline(2)), ("s" * 40, _baseline(1))]) == []
    assert gate.chain_problems([("x" * 40, None), ("s" * 40, _baseline(2))]) == []
    assert gate.chain_problems([("x" * 40, _baseline(1)), ("s" * 40, None)]) == [
        "the baseline is removed at ssssssssssss"
    ]


EXPECTED = {"repository": "studio", "branch": "refs/heads/main", "pipeline": "gate"}


def test_a_reported_commit_missing_here_is_unverifiable_not_ignored():
    record = {**EXPECTED, "result": "succeeded", "commits": ["a" * 40, "b" * 40]}

    with pytest.raises(gate.Unverifiable):
        gate.choose_accepted(
            "f" * 40,
            record,
            EXPECTED,
            is_ancestor=lambda older, newer: True,
            exists=lambda commit: commit != "b" * 40,
        )


def test_a_present_commit_off_the_line_is_still_ignored():
    record = {**EXPECTED, "result": "succeeded", "commits": ["a" * 40, "c" * 40]}

    chosen = gate.choose_accepted(
        "f" * 40,
        record,
        EXPECTED,
        is_ancestor=lambda older, newer: older == newer or older == "a" * 40,
        exists=lambda commit: True,
    )

    assert chosen == ("a" * 40, "record")


# --- Interactions with the earlier clearance contract ----------------------------------------------


def test_chain_output_names_no_file_or_rule_and_survives_malformed_data():
    labels = ("label-zq9-secretish.py", "ZQ901")

    def rows(count: int) -> bytes:
        row = {"file": labels[0], "rule": labels[1], "count": count}
        return json.dumps({"ruff-lint": [row], "ruff-format": [], "mypy": []}).encode()

    grown = gate.chain_problems([("x" * 40, rows(1)), ("y" * 40, rows(3))])
    broken = gate.chain_problems(
        [("x" * 40, rows(1)), ("y" * 40, b'{"ruff-lint": [{"file": "zq9-raw')]
    )
    odd = gate.chain_problems([("x" * 40, rows(1)), ("y" * 40, b'{"ruff-lint": [{"file": 3}]}')])

    assert grown == ["ruff-lint: a kept finding grew from 1 to 3 at yyyyyyyyyyyy"]
    assert broken == ["the baseline at yyyyyyyyyyyy could not be read"]
    assert odd == ["the baseline at yyyyyyyyyyyy could not be read"]
    for line in grown + broken + odd:
        assert not any(label in line for label in labels) and "zq9" not in line


def test_paths_the_line_reader_cannot_carry_are_refused_by_name():
    problems = gate.tree_problems([_entry("docs/two\nlines.md"), _entry("docs/ret\rurn.md")])

    assert len(problems) == 2
    assert all("unrepresentable path" in problem for problem in problems)


def test_refusals_without_a_reference_name_no_path():
    assert gate.safe_refusal("config/credentials.json: credential file name", {}) == (
        "Refused: (a path): credential file name"
    )
    assert (
        gate.safe_refusal(f"docs/{GUID}/credentials.json: credential file name", VALUES)
        == "Refused: docs/ (a folder name): credential file name"
    )


def test_every_class_of_a_file_is_reported_and_the_file_removed_once(tmp_path):
    root = _inventory(tmp_path / "repo")
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "both.log").write_text(f"{GUID} and fabrikamacr\n", "utf-8")
    (evidence / "keep.log").write_text("synthetic\n", "utf-8")

    assert gate.evidence_value_leaks(evidence, root) == [
        ("both.log", "guid"),
        ("both.log", "resource"),
    ]
    report = gate.remove_rejected_evidence(evidence, root)

    assert report.removed == 1 and report.failed == 0
    assert report.lines == ["Removed rejected evidence at both.log (guid, resource)"]
    assert sorted(p.name for p in evidence.iterdir()) == ["keep.log"]


def test_the_working_copy_check_reads_each_links_written_target(tmp_path):
    root = _inventory(tmp_path / "repo")
    (root / "docs").mkdir()
    (root / "docs/readme.md").write_text("plain\n", "utf-8")
    (root / "server").mkdir()
    (root / "packages/server/src").mkdir(parents=True)
    os.symlink("../../../server", root / "packages/server/src/server")
    os.symlink(f"./{GUID}/../readme.md", root / "docs/pointer.md")
    os.symlink(f"../missing-{GUID}", root / "docs/folder-link")
    manifest = [
        "source-of-truth/AZURE_INVENTORY.md",
        "docs/readme.md",
        "docs/pointer.md",
        "docs/folder-link",
        "packages/server/src/server",
    ]

    found = gate.release_value_leaks(root, manifest)

    assert found == [("docs/ (a link target)", "guid"), ("docs/ (a link target)", "guid")]
    assert gate.release_value_leaks(root, [manifest[0], manifest[1], manifest[4]]) == []
