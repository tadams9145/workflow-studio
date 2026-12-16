"""Gaining, losing or changing a certified type is a named change that needs review."""

import json
from typing import Any

import pytest
from workflow_studio_sdk import ReleaseContract, WorkflowBundle, compare_releases, compare_workflows
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.cli import main as cli
from workflow_studio_sdk.contracts import ReleaseMaterial, ReleaseRecord, Workflow, digest
from workflow_studio_sdk.workflow_diff import format_workflow_diff

from studio_tests import sample_type

TICKETS = sample_type.TYPE
# The same blocks and graphs under another definition, version or type ID.
REWORDED = TICKETS.model_copy(update={"noun": "helpdesk review"})
NEXT_VERSION = TICKETS.model_copy(update={"version": 2})
ANOTHER_TYPE = TICKETS.model_copy(update={"id": "helpdesk-review"})
PATH = "/workflow/certified_type"


def _spec(kind: CertifiedType | None, **options: Any) -> Workflow:
    document = sample_type.workflow(**options).model_dump(mode="json")
    if kind is not None:
        document["certified_type"] = kind.pin().model_dump()
    return Workflow.model_validate(document)


def _operations(spec: Workflow) -> list[Any]:
    used = {node.operation for node in spec.nodes}
    return [op for op in [sample_type.MODEL] if op.id in used]


def _bundle(kind: CertifiedType | None, **options: Any) -> WorkflowBundle:
    spec = _spec(kind, **options)
    return WorkflowBundle.build(spec, _operations(spec), certified_type=kind)


def _release(kind: CertifiedType | None, number: int = 1, **options: Any) -> ReleaseContract:
    spec = _spec(kind, **options)
    material = ReleaseMaterial(
        spec=spec,
        operations={op.id: op for op in _operations(spec)},
        team="lab",
        certified_type=kind,
    )
    return ReleaseContract(
        schema_version=2,
        release=ReleaseRecord(
            id=f"rel_{number:024x}",
            workflow_id=spec.id,
            version=number,
            digest=digest(material),
            material=material,
            created_at="2026-11-17T00:00:00Z",
        ),
    )


CHANGES = {
    "added": (None, TICKETS, "added"),
    "removed": (TICKETS, None, "removed"),
    "another definition": (TICKETS, REWORDED, "changed"),
    "another version": (TICKETS, NEXT_VERSION, "changed"),
    "another type": (TICKETS, ANOTHER_TYPE, "changed"),
}


def test_the_replacements_differ_from_the_type_in_exactly_one_part_of_the_pin():
    pin = TICKETS.pin()
    assert (REWORDED.pin().id, REWORDED.pin().version) == (pin.id, pin.version)
    assert REWORDED.pin().digest != pin.digest
    assert (NEXT_VERSION.pin().id, NEXT_VERSION.pin().version) == (pin.id, 2)
    assert (ANOTHER_TYPE.pin().id, ANOTHER_TYPE.pin().version) == ("helpdesk-review", pin.version)


@pytest.mark.parametrize("name", sorted(CHANGES))
def test_a_release_that_gains_loses_or_changes_its_type_needs_review(name):
    before, after, _ = CHANGES[name]
    report = compare_releases(_release(before, 1), _release(after, 2))
    assert report.status == "review_required"
    assert [(change.kind, change.code, change.path) for change in report.changes] == [
        ("review_required", "certified_type_changed", PATH)
    ]
    assert report.changes[0].remediation.startswith("Review the behavior")


@pytest.mark.parametrize("name", sorted(CHANGES))
def test_a_bundle_that_gains_loses_or_changes_its_type_names_the_change(name):
    before, after, action = CHANGES[name]
    diff = compare_workflows(_bundle(before), _bundle(after))
    assert diff.changed
    assert [(change.category, change.action, change.path) for change in diff.changes] == [
        ("certified_type", action, PATH)
    ]
    message = diff.changes[0].message
    for kind in (before, after):
        if kind is not None:
            assert f"{kind.id} version {kind.version}" in message
            assert kind.pin().digest not in message
    assert f"{action} certified_type {PATH}" in format_workflow_diff(diff)


def test_a_type_change_is_reported_beside_every_other_change():
    report = compare_releases(_release(None, 1), _release(TICKETS, 2, version=2))
    assert report.status == "review_required"
    assert [change.code for change in report.changes] == ["certified_type_changed", "logic_changed"]
    diff = compare_workflows(_bundle(None), _bundle(TICKETS, version=2))
    assert ("certified_type", "added", PATH) in {
        (change.category, change.action, change.path) for change in diff.changes
    }
    assert ("node", "/workflow/nodes/calculate/logic") in {
        (change.category, change.path) for change in diff.changes
    }
    # A change that breaks the wire shape still decides the status.
    wider = sample_type.workflow().model_dump(mode="json")
    wider["inputs"].append({"name": "region", "type": "string"})
    wider["example_input"]["region"] = "emea"
    material = ReleaseMaterial(
        spec=Workflow.model_validate(wider),
        operations={sample_type.MODEL.id: sample_type.MODEL},
        team="lab",
    )
    record = ReleaseRecord(
        id=f"rel_{3:024x}",
        workflow_id=material.spec.id,
        version=3,
        digest=digest(material),
        material=material,
        created_at="2026-11-17T00:00:00Z",
    )
    breaking = compare_releases(
        _release(TICKETS, 1), ReleaseContract(schema_version=2, release=record)
    )
    assert breaking.status == "breaking"
    assert [(change.kind, change.code) for change in breaking.changes] == [
        ("breaking", "field_added"),
        ("review_required", "certified_type_changed"),
    ]


@pytest.mark.parametrize("kind", [None, TICKETS])
def test_two_releases_of_one_type_or_of_none_compare_as_they_did_before(kind):
    same = compare_releases(_release(kind, 1), _release(kind, 1))
    assert (same.status, same.changes) == ("compatible", [])
    renumbered = compare_releases(_release(kind, 1), _release(kind, 2))
    assert (renumbered.status, renumbered.changes) == ("compatible", [])
    report = compare_releases(_release(kind, 1), _release(kind, 2, version=2))
    assert [(change.kind, change.code) for change in report.changes] == [
        ("review_required", "logic_changed")
    ]
    assert not compare_workflows(_bundle(kind), _bundle(kind)).changed
    diff = compare_workflows(_bundle(kind), _bundle(kind, version=2))
    assert "certified_type" not in {change.category for change in diff.changes}
    assert {(change.category, change.path) for change in diff.changes} == {
        ("node", "/workflow/nodes/calculate/logic")
    }


def test_the_command_line_reports_a_type_change_as_needing_review(tmp_path, capsys):
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(_release(TICKETS, 1).dumps(), encoding="utf-8")
    after.write_text(_release(None, 2).dumps(), encoding="utf-8")
    assert cli(["compare-releases", str(before), str(after)]) == 3
    said = json.loads(capsys.readouterr().out)
    assert said["status"] == "review_required"
    assert [change["code"] for change in said["changes"]] == ["certified_type_changed"]

    old, new = tmp_path / "old.bundle.json", tmp_path / "new.bundle.json"
    old.write_text(_bundle(TICKETS).dumps(), encoding="utf-8")
    new.write_text(_bundle(None).dumps(), encoding="utf-8")
    assert cli(["diff", str(old), str(new), "--json"]) == 0
    said = json.loads(capsys.readouterr().out)
    assert [(change["category"], change["action"]) for change in said["changes"]] == [
        ("certified_type", "removed")
    ]
