"""The SDK ships every certified type that reserves a workflow ID, generated from the packs."""

import json
import sys
from dataclasses import replace
from importlib.resources import files
from typing import Any

import pytest
from workflow_studio_sdk import certified_types as types
from workflow_studio_sdk import validation as sdk_validation
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_server import pricing_demo, type_packs
from workflow_studio_server.packs import pricing as pricing_pack

from scripts import build_certified_types
from studio_tests import sample_type
from studio_tests import test_certified_types as type_tests

SHIPPED = files("workflow_studio_sdk").joinpath("certified_types.json")


def _reserving():
    return [pack.descriptor for pack in type_packs.packs() if pack.descriptor.workflow_id]


def test_the_shipped_definitions_are_exactly_the_ones_the_studio_offers():
    offered = _reserving()
    assert [kind.id for kind in offered] == ["pricing-review"]
    assert [kind.pin() for kind in build_certified_types.reserving()] == [
        kind.pin() for kind in offered
    ]
    shipped = types.builtin()
    assert [kind.pin() for kind in shipped] == [kind.pin() for kind in offered]
    assert [kind.document() for kind in shipped] == [kind.document() for kind in offered]
    # A type that reserves no workflow ID travels with its workflow, so it is not shipped.
    assert sample_type.TYPE.pin() not in {kind.pin() for kind in shipped}
    assert all(kind.workflow_id is not None for kind in shipped)


def test_the_definitions_are_read_from_package_data_with_no_studio_at_all(monkeypatch):
    types._shipped.cache_clear()
    with monkeypatch.context() as without_studio:
        for name in [
            name for name in sys.modules if name.split(".")[0] == "workflow_studio_server"
        ]:
            without_studio.setitem(sys.modules, name, None)
        with pytest.raises(ImportError):
            __import__("workflow_studio_server")
        shipped = types.builtin()
        governing = types.applicable(pricing_demo.workflow(), shipped)
    assert governing is not None and governing.workflow_id == pricing_demo.WORKFLOW_ID
    assert governing.pin() == type_packs.get("pricing-review").descriptor.pin()
    document = json.loads(SHIPPED.read_text(encoding="utf-8"))
    assert [item["id"] for item in document["types"]] == [kind.id for kind in shipped]


def _spoil(kind: CertifiedType) -> None:
    """Change everything a caller can reach on a definition it was handed."""
    kind.variants[0].nodes[0].equals = "something else"
    kind.variants[0].nodes.pop()
    kind.variants[0].edges.clear()
    kind.variants[-1].inputs.clear()
    kind.templates()[0].nodes.clear()
    kind.document()["roles"].clear()
    kind.model_dump(mode="json")["variants"].clear()


def test_each_caller_gets_definitions_of_its_own_that_no_other_caller_can_change():
    first = types.builtin()
    assert isinstance(first, tuple)
    pins = [kind.pin() for kind in first]
    documents = [kind.document() for kind in first]
    dumped = [kind.model_dump(mode="json") for kind in first]
    variants = [pricing_demo.workflow(include_summary=flag) for flag in (True, False)]
    assert list(first[0].variants) == variants
    for kind in first:
        _spoil(kind)
    assert list(first[0].variants) != variants  # the caller changed its own copy

    second = types.builtin()
    assert second is not first
    assert all(mine is not theirs for mine, theirs in zip(first, second, strict=True))
    assert [kind.pin() for kind in second] == pins
    assert [kind.document() for kind in second] == documents
    assert [kind.model_dump(mode="json") for kind in second] == dumped
    assert list(second[0].variants) == variants
    assert types.structure(pricing_demo.workflow(), second[0]) == []
    # Even the spoiled copy still checks by the definition it was validated with.
    assert [kind.pin() for kind in first] == pins
    assert types.structure(pricing_demo.workflow(), first[0]) == []


def test_nothing_a_caller_does_to_a_built_in_definition_changes_what_the_checks_answer(
    monkeypatch,
):
    catalog = type_tests.pricing_tests.CATALOG
    cases = [type_tests._recorded(name, summary) for name, summary in type_tests._REFUSED]
    review = next(node for node in pricing_demo.workflow().nodes if node.kind == "review")
    reviewed = {name: {"value": name} for name in review.bindings}
    packet = (
        {**reviewed, "ai_summary": "A draft."},
        {**dict.fromkeys(reviewed, "derived"), "ai_summary": "ai_draft"},
    )

    def answers() -> list[Any]:
        return [
            *(sdk_validation.validate(spec, catalog) for spec, _ in cases),
            sdk_validation.validate(pricing_demo.workflow(), catalog),
            sdk_validation.validate(pricing_demo.workflow(include_summary=False), catalog),
            sdk_validation.review_annotation(pricing_demo.workflow()),
            sdk_validation.approved_result(pricing_demo.workflow(), *packet),
        ]

    before = answers()
    assert [[issue.model_dump() for issue in found] for found in before[: len(cases)]] == [
        recorded for _, recorded in cases
    ]
    for _ in range(3):
        for kind in types.builtin():
            _spoil(kind)
    assert answers() == before

    # The checks read the shipped definitions once; they never ask for a copy of their own.
    def no_copies() -> Any:
        raise AssertionError("A check asked for its own copy of the built-in definitions.")

    monkeypatch.setattr(types, "builtin", no_copies)
    assert not hasattr(sdk_validation, "builtin")
    assert answers() == before


def test_the_generator_writes_the_shipped_file_and_its_check_detects_any_difference(
    tmp_path, capsys
):
    assert SHIPPED.read_text(encoding="utf-8") == build_certified_types.shipped_text()
    assert build_certified_types.SHIPPED.read_bytes() == SHIPPED.read_bytes()

    def run(*arguments: str) -> int:
        status = build_certified_types.main(list(arguments))
        capsys.readouterr()
        return status

    assert run("--check") == 0  # the shipped file is what the packs offer now
    copy = tmp_path / "certified_types.json"
    assert run("--check", "--output", str(copy)) == 1  # a missing file is a difference
    assert not copy.exists()
    assert run("--output", str(copy)) == 0
    assert copy.read_bytes() == SHIPPED.read_bytes()
    assert run("--check", "--output", str(copy)) == 0

    edited = json.loads(copy.read_text(encoding="utf-8"))
    edited["types"][0]["noun"] = "price review"
    by_hand = json.dumps(edited, indent=2, sort_keys=True) + "\n"
    copy.write_text(by_hand, encoding="utf-8")
    assert run("--check", "--output", str(copy)) == 1
    assert copy.read_text(encoding="utf-8") == by_hand  # the check writes nothing


def _moved_on(change) -> type_packs.TypePack:
    """The pricing pack after an edit to its type that the shipped file does not have yet."""
    document = pricing_pack.PACK.descriptor.document()
    change(document)
    return replace(pricing_pack.PACK, descriptor=CertifiedType.model_validate(document))


def _reworded(document):
    document["noun"] = "price review"


def _regraphed(document):
    for variant in document["variants"]:
        for node in variant["nodes"]:
            if node["kind"] in ("review", "publish"):
                node["bindings"].pop("note")


@pytest.mark.parametrize("change", [_reworded, _regraphed])
def test_a_pack_that_moves_on_from_the_shipped_file_fails_the_check_and_can_be_regenerated(
    change, tmp_path, monkeypatch, capsys
):
    moved = _moved_on(change)
    monkeypatch.setattr(pricing_pack, "PACK", moved)
    assert build_certified_types.main(["--check"]) == 1
    assert "certified_types.json" in capsys.readouterr().out
    copy = tmp_path / "certified_types.json"
    assert build_certified_types.main(["--output", str(copy)]) == 0
    (written,) = json.loads(copy.read_text(encoding="utf-8"))["types"]
    assert CertifiedType.model_validate(written).pin() == moved.descriptor.pin()
    assert moved.descriptor.pin() != types.builtin()[0].pin()


def test_the_generator_does_not_need_the_shipped_file_to_agree_with_the_packs_already(
    monkeypatch,
):
    # A pack is checked against its own definition, so a pack whose graphs have changed
    # still fits itself. Loading the packs refuses it until the shipped file is regenerated.
    moved = _moved_on(_regraphed)
    type_packs.check(moved)
    type_packs.check(pricing_pack.PACK)
    monkeypatch.setattr(pricing_pack, "PACK", moved)
    with pytest.raises(ValueError, match="scripts/build_certified_types.py"):
        type_packs._registry.__wrapped__()
