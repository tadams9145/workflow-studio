"""The table of certified-type documents is current, and the SDK answers each row as recorded.

The TypeScript client's tests read the same table and must give the same answers, so a rule
that changes in one language and not the other fails one of the two suites.
"""

import json
import runpy
import sys
from collections import Counter
from typing import Any

import pytest
from workflow_studio_sdk import ReleaseContract, WorkflowBundle
from workflow_studio_sdk.contracts import digest, encoded

from scripts import build_type_parity
from studio_tests import test_certified_types as type_tests

TABLE: dict[str, Any] = json.loads(build_type_parity.FIXTURE.read_text(encoding="utf-8"))
PARTS: dict[str, str] = TABLE["parts"]
ROWS: dict[str, dict[str, Any]] = {row["name"]: row for row in TABLE["rows"]}
DOCUMENTS = [row for row in ROWS.values() if row["kind"] in ("release", "bundle")]
DIFFERENCES: dict[str, dict[str, Any]] = {row["name"]: row for row in TABLE["differences"]}


def _text(name: str) -> str:
    return build_type_parity.text_of(ROWS[name], PARTS)


def test_the_table_is_exactly_what_the_generator_writes_now(tmp_path, capsys):
    assert build_type_parity.main(["--check"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": 1,
        "drift": [],
        "rows": len(ROWS),
    }
    copy = tmp_path / "table.json"
    assert build_type_parity.main(["--check", "--output", str(copy)]) == 1  # a missing file
    assert not copy.exists()
    assert build_type_parity.main(["--output", str(copy)]) == 0
    assert copy.read_bytes() == build_type_parity.FIXTURE.read_bytes()
    edited = copy.read_text(encoding="utf-8").replace('"accepted": false', '"accepted": true', 1)
    copy.write_text(edited, encoding="utf-8")
    assert build_type_parity.main(["--check", "--output", str(copy)]) == 1
    assert copy.read_text(encoding="utf-8") == edited  # the check writes nothing
    capsys.readouterr()


def test_a_table_that_differs_only_in_its_line_endings_is_stale(tmp_path, capsys):
    copy = tmp_path / "table.json"
    current = build_type_parity.FIXTURE.read_bytes()
    assert b"\r" not in current
    copy.write_bytes(current.replace(b"\n", b"\r\n"))
    assert build_type_parity.main(["--check", "--output", str(copy)]) == 1
    assert json.loads(capsys.readouterr().out)["drift"] == [copy.name]
    copy.write_bytes(current)
    assert build_type_parity.main(["--check", "--output", str(copy)]) == 0
    capsys.readouterr()


def test_the_generator_finds_this_checkout_with_no_python_path(monkeypatch):
    script = build_type_parity.ROOT / "scripts" / "build_type_parity.py"
    root = str(build_type_parity.ROOT)
    # As `python scripts/build_type_parity.py` starts: the script's own directory on the
    # path, and neither the repository root nor anything first-party loaded from it.
    elsewhere = [entry for entry in sys.path if entry not in ("", ".", root)]
    monkeypatch.setattr(sys, "path", [str(script.parent), *elsewhere])
    for name in [name for name in sys.modules if name.split(".")[0] == "examples"]:
        monkeypatch.delitem(sys.modules, name)
    loaded = runpy.run_path(str(script), run_name="build_type_parity")
    assert loaded["FIXTURE"] == build_type_parity.FIXTURE
    assert sys.path[:2] == [f"{root}/packages/workflow-studio-sdk/src", root]
    found = sys.modules["examples.supplier_approval.build_bundle"].__file__
    assert found is not None and found.startswith(root)


@pytest.mark.parametrize("name", sorted(ROWS))
def test_the_sdk_answers_each_row_as_recorded(name):
    row = ROWS[name]
    assert build_type_parity.answer(row, ROWS, PARTS) == row["expect"]
    assert row["about"].endswith(".") and set(row) >= {"name", "kind", "about", "expect"}


@pytest.mark.parametrize("row", DOCUMENTS, ids=lambda row: row["name"])
def test_an_accepted_document_is_stored_under_the_digest_of_its_own_text(row):
    text = build_type_parity.text_of(row, PARTS)
    expect = row["expect"]
    if not expect["accepted"]:
        assert expect["refused_by"] in {
            "text",
            "definition",
            "workflow",
            "carried",
            "form",
            "graph",
            "type",
        }
        return
    assert "refused_by" not in expect and "issues" not in expect
    assert expect.get("type_issues", []) == []
    wire = json.loads(text)
    if row["kind"] == "release":
        contract = ReleaseContract.load(text)
        material = wire["release"]["material"]
        assert expect["digest"] == wire["release"]["digest"] == digest(material)
        kept = contract.release.material.certified_type
        assert "as_stored" not in expect and encoded(contract) == encoded(wire)
    else:
        bundle = WorkflowBundle.load(text)
        material = wire["content"]
        assert expect["digest"] == wire["digest"] == digest(bundle.content)
        kept = bundle.content.certified_type
        if expect.get("as_stored", True):
            assert expect["digest"] == digest(material) and encoded(bundle) == encoded(wire)
        else:
            # Only a version-1 bundle is read from another way of writing its ordinary
            # entries, and its digest is that of the stored form, not of the text.
            assert bundle.version == 1 and encoded(bundle) != encoded(wire)
            assert expect["digest"] != digest(material)
    if kept is None:
        assert "carried" not in expect and "certified_type" not in material
    else:
        # The pin is the digest of the carried definition exactly as the document writes it.
        assert expect["carried"] == {
            "valid": True,
            "stored_form": True,
            "pin": kept.pin().model_dump(),
        }
        assert kept.pin().digest == digest(material["certified_type"])


def test_the_table_covers_every_kind_of_document_the_two_languages_must_agree_on():
    assert len(ROWS) == len(TABLE["rows"]) >= 60
    kinds = Counter(row["kind"] for row in ROWS.values())
    assert set(kinds) == {"release", "bundle", "saved_result", "comparison"}
    answers = Counter(
        (row["name"].split("/")[0], row["kind"], row["expect"]["accepted"]) for row in DOCUMENTS
    )
    for family in ("pricing", "tickets"):
        for kind in ("release", "bundle"):
            assert answers[(family, kind, True)] and answers[(family, kind, False)], (family, kind)
    assert answers[("unpinned", "release", True)] and answers[("unpinned", "bundle", True)]
    assert answers[("supplier", "bundle", True)] and answers[("supplier", "bundle", False)]
    reasons = Counter(row["expect"].get("refused_by") for row in DOCUMENTS)
    assert all(reasons[reason] for reason in ("definition", "carried", "form", "graph", "type"))
    # Every refused pricing change that was recorded is a row, as a release.
    for name, include_summary in type_tests._REFUSED:
        label = "with-summary" if include_summary else "without-summary"
        row = ROWS[f"pricing/refused/{name}/{label}"]
        assert row["kind"] == "release" and row["expect"]["accepted"] is False
        assert row["expect"]["type_issues"], name
    assert len(type_tests._REFUSED) == len(type_tests.RECORDED) == 28
    # Some are refused by the type alone: nothing is wrong with them as plain graphs.
    for family in ("pricing", "tickets", "supplier", "numbers"):
        assert any(
            row["expect"].get("refused_by") == "type" and row["name"].startswith(family)
            for row in DOCUMENTS
        ), family


def test_every_saved_result_and_comparison_reads_an_accepted_release():
    saved = [row for row in ROWS.values() if row["kind"] == "saved_result"]
    compared = [row for row in ROWS.values() if row["kind"] == "comparison"]
    for row in saved:
        release = ROWS[row["release"]]
        assert release["kind"] == "release" and release["expect"]["accepted"]
        assert set(row["expect"]) in ({"saved"}, {"refused"})
    assert {"saved", "refused"} == {next(iter(row["expect"])) for row in saved}
    for row in compared:
        for side in ("before", "after"):
            assert ROWS[row[side]]["kind"] == "release" and ROWS[row[side]]["expect"]["accepted"]
    statuses = {row["expect"]["status"] for row in compared}
    assert statuses == {"compatible", "review_required", "breaking"}
    changed = [
        row["name"]
        for row in compared
        if "certified_type_changed" in {change["code"] for change in row["expect"]["changes"]}
    ]
    assert len(changed) >= 5


def test_the_documents_answered_differently_on_purpose_name_no_certified_type():
    assert len(DIFFERENCES) == len(TABLE["differences"]) >= 5
    assert not set(DIFFERENCES) & set(ROWS)
    for name, row in DIFFERENCES.items():
        assert build_type_parity.answer(row, ROWS, PARTS) == row["expect"], name
        # The client's answer is the opposite one, held by its own tests.
        assert row["client"] == {"accepted": not row["expect"]["accepted"]}
        assert row["why"].endswith(".") and row["about"].endswith(".")
        text = build_type_parity.text_of(row, PARTS)
        assert "certified_type" not in text and "carried" not in row["expect"]
        # Nor does any use a model operation other than the built-in one. The client refused
        # those outright before it read types, so such a document could not show that a
        # difference is older than certified types.
        wire = json.loads(text)
        holder = wire["release"]["material"] if row["kind"] == "release" else wire["content"]
        operations = holder["operations"]
        for operation in operations.values() if row["kind"] == "release" else operations:
            built_in = operation["id"] == "model.summary.v1"
            assert operation["connection"] != "scripted-model" or built_in, name
    kinds = {(row["kind"], row["expect"]["accepted"]) for row in DIFFERENCES.values()}
    assert kinds == {("bundle", True), ("bundle", False), ("release", True)}


def test_the_table_holds_the_rows_this_round_of_fixes_was_asked_for():
    def accepted(name: str) -> bool:
        return bool(ROWS[name]["expect"]["accepted"])

    # A boolean equals only the same boolean; 1 and 1.0 stay one number.
    assert not accepted("numbers/refused/true-for-one")
    assert not accepted("numbers/refused/one-where-the-type-says-true")
    assert accepted("numbers/release/true-where-the-type-says-true")
    assert accepted("numbers/release/whole-numbers-as-fractions")
    # Each limit of a definition has a row on either side of it.
    for kept, refused in (
        ("description-of-400-characters", "description-of-401-characters"),
        ("twelve-roles", "thirteen-roles"),
        ("four-graphs", "five-graphs"),
    ):
        assert accepted(f"definitions/release/{kept}")
        assert ROWS[f"definitions/refused/{refused}"]["expect"]["refused_by"] == "definition"
    assert ROWS["definitions/refused/unknown-kind-of-block"]["expect"]["carried"] == {
        "valid": False
    }
    # A version-1 bundle that carries a type is read as the SDK stores it.
    lenient = [row["name"] for row in DOCUMENTS if row["expect"].get("as_stored") is False]
    assert len(lenient) >= 5 and all(name.startswith("supplier/bundle/") for name in lenient)
    assert not accepted("supplier/refused/default-left-out-under-the-digest-of-the-text")
    # Numbers and nesting: one row on either side of each limit.
    for kept, refused in (
        (
            "supplier/bundle/expecting-the-largest-number-every-client-reads",
            "supplier/refused/expecting-a-number-no-client-reads-exactly",
        ),
        (
            "supplier/bundle/expecting-a-result-nested-as-deep-as-the-format-allows",
            "supplier/refused/expecting-a-result-nested-too-deep",
        ),
        (
            "supplier/release/numbered-as-high-as-every-client-reads",
            "supplier/refused/release-numbered-beyond-every-client",
        ),
        (
            "numbers/release/largest-number-every-client-reads-in-another-graph",
            "numbers/refused/number-no-client-reads-exactly-in-another-graph",
        ),
    ):
        assert accepted(kept) and not accepted(refused)
    # A kept number keeps its written form, on a pinned type and on the pricing review.
    for label in ("tickets-with-summary", "pricing-with-summary", "score-gate"):
        for name, written in (("whole-number-written-as-a-fraction", "1.0"), ("whole-number", "1")):
            saved = ROWS[f"saved/{label}/{name}"]["expect"]["saved"]["fields"]
            assert json.dumps(next(iter(saved.values()))) == written
    for label in ("tickets-with-summary", "pricing-with-summary"):
        beside = ROWS[f"saved/{label}/fraction-beside-the-labelled-draft"]["expect"]["saved"]
        assert json.dumps(next(iter(beside["fields"].values()))) == "1.0"
        assert "ai_summary" not in beside["fields"]


def test_a_document_s_text_is_the_concatenation_of_its_pieces():
    shared = 0
    for row in DOCUMENTS:
        text = build_type_parity.text_of(row, PARTS)
        assert text.isascii() and "".join(text.split("\n")) == text.strip("\n")
        shared += sum(type(piece) is dict for piece in row["text"])
        for piece in row["text"]:
            assert type(piece) is str or set(piece) == {"part"} and piece["part"] in PARTS
    assert shared > len(DOCUMENTS)
    written = [*DOCUMENTS, *DIFFERENCES.values()]
    used = {p["part"] for row in written for p in row["text"] if type(p) is dict}
    assert used == set(PARTS)


def test_the_exported_project_is_the_one_the_sdk_writes_for_the_pinned_release():
    from workflow_studio_sdk.integration import generate_integration_project

    project = TABLE["project"]
    text = _text(project["release"])
    contract = ReleaseContract.load(text)
    assert contract.release.material.certified_type is not None
    assert project["files"] == generate_integration_project(contract, "typescript")
    assert project["files"]["release-contract.json"] == contract.dumps() == text
    assert {"check-release.mjs", "workflow.ts", "consumer-lock.json"} <= set(project["files"])
