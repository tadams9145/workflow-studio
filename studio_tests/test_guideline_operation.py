"""Installed types may declare a per-line check using an exact approved table pin."""

from contextlib import closing

import pytest
from pydantic import ValidationError
from workflow_studio_sdk import WorkflowBundle, definition_digest, validate
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.contracts import Denied, Workflow
from workflow_studio_sdk.validation import projection_fields, validate_graph
from workflow_studio_server import runtime

from studio_tests import sample_type

OPERATION = {"kind": "per_line", "trigger": "check", "context": "pricing_line"}


def type_document(*, marker_version=1, evaluator="workflow-studio.eval/1"):
    document = sample_type.TYPE.document()
    for role in document["roles"]:
        if role["kind"] == "logic":
            role["guideline_operation"] = OPERATION
    for variant in document["variants"]:
        logic = variant["nodes"][0]
        frozen = variant["logic_definitions"].pop(logic["logic"]["digest"])
        frozen["definition"]["evaluator"] = evaluator
        if marker_version is not None:
            frozen["definition"]["references"] = {
                "pricing_guidelines": {
                    "version": marker_version,
                    "key": "rule_id",
                    "fields": [{"name": "rule_id", "type": "string"}],
                    "rows": [{"rule_id": "synthetic"}],
                }
            }
        frozen["digest"] = definition_digest(frozen["definition"])
        logic["logic"]["digest"] = frozen["digest"]
        variant["logic_definitions"][frozen["digest"]] = frozen
        logic["guideline_operation"] = OPERATION
        logic["bindings"] = {}
        for node in variant["nodes"][1:]:
            # The per-row evaluator's inputs and outputs are internal to the check.
            sources = {
                "queue": "severity",
                "reason": "contract_tier",
                "remaining_minutes": "age_minutes",
            }
            for name, binding in node["bindings"].items():
                if binding["source"] == logic["id"]:
                    binding.update(source="input", field=sources[name])
    return document


def test_only_a_pinned_available_type_can_use_the_per_line_check():
    kind = CertifiedType.model_validate(type_document())
    document = kind.templates()[1].model_dump(mode="json")
    document["certified_type"] = kind.pin().model_dump(mode="json")
    spec = Workflow.model_validate(document)
    pin = spec.nodes[0].logic
    assert (
        validate(spec, {}, types=[kind], approved_rules={(pin.id, pin.version): pin.digest}) == []
    )
    for approvals in (
        {},
        {("different-table", pin.version): pin.digest},
        {(pin.id, pin.version + 1): pin.digest},
        {(pin.id, pin.version): "0" * 64},
    ):
        assert {i.code for i in validate(spec, {}, types=[kind], approved_rules=approvals)} == {
            "rule_unapproved"
        }
    assert {i.code for i in validate(spec, {})} == {"certified_type_unavailable"}
    assert "guideline_operation" in {i.code for i in validate_graph(spec, {})}
    document.pop("certified_type")
    assert "guideline_operation" in {
        i.code for i in validate(Workflow.model_validate(document), {})
    }


@pytest.mark.parametrize(
    "marker,evaluator",
    [
        (None, "workflow-studio.eval/1"),
        (2, "workflow-studio.eval/1"),
        (1, "workflow-studio.eval/2"),
    ],
)
def test_descriptor_cannot_bypass_table_compatibility(marker, evaluator):
    with pytest.raises(ValidationError, match="guideline_operation"):
        CertifiedType.model_validate(type_document(marker_version=marker, evaluator=evaluator))


@pytest.mark.parametrize(
    "field,value", [("trigger", None), ("context", "input"), ("hook", "evaluate")]
)
def test_operation_requires_explicit_context_and_trigger(field, value):
    document = type_document()["variants"][1]
    operation = dict(OPERATION)
    if value is None:
        operation.pop(field)
    else:
        operation[field] = value
    document["nodes"][0]["guideline_operation"] = operation
    with pytest.raises(ValidationError, match="guideline_operation"):
        Workflow.model_validate(document)


def test_ordinary_rules_still_require_bindings():
    document = sample_type.workflow(include_summary=False).model_dump(mode="json")
    document["nodes"][0]["bindings"] = {}
    assert "bindings" in {i.code for i in validate_graph(Workflow.model_validate(document), {})}


def test_type_must_declare_its_check_and_its_row_outputs_cannot_feed_the_graph():
    document = type_document()
    document["roles"][0].pop("guideline_operation")
    with pytest.raises(ValidationError, match="guideline_operation"):
        CertifiedType.model_validate(document)

    document = type_document()
    for node in document["variants"][1]["nodes"][1:]:
        node["bindings"]["queue"] = {"source": "calculate", "field": "queue"}
    with pytest.raises(ValidationError, match="binding_field"):
        CertifiedType.model_validate(document)


def test_review_and_save_can_bind_the_fixed_pricing_outputs():
    expected = {
        "route": ["standard-review", "senior-review", "return-to-preparer"],
        "outcome": [
            "eligible",
            "additional_review",
            "open_change",
            "insufficient",
            "outside_scope",
        ],
        "approval_level": ["standard", "senior"],
    }
    document = type_document()
    for variant in document["variants"]:
        for node in variant["nodes"]:
            if node["kind"] == "operation":
                node["bindings"]["queue"] = {"source": "calculate", "field": "route"}
            if node["kind"] in {"review", "publish"}:
                node["bindings"] = {
                    name: {"source": "calculate", "field": name} for name in expected
                }
    kind = CertifiedType.model_validate(document)
    with_summary, without_summary = kind.templates()
    for spec in (with_summary, without_summary):
        spec.certified_type = kind.pin()
        operations = {sample_type.MODEL.id: sample_type.MODEL} if spec == with_summary else {}
        assert validate(spec, operations, types=[kind]) == []
        fields = projection_fields(spec, operations, spec.nodes[-1])
        assert {field.name: field.enum for field in fields} == expected
        assert all(
            field.type == "string" and field.required and not field.nullable for field in fields
        )


def test_export_preserves_the_operation_and_exact_pin():
    kind = CertifiedType.model_validate(type_document())
    workflow = kind.templates()[1].model_dump(mode="json")
    workflow["certified_type"] = kind.pin().model_dump(mode="json")
    bundle = WorkflowBundle.build(Workflow.model_validate(workflow), [], certified_type=kind)
    restored = WorkflowBundle.load(bundle.dumps())
    assert restored.content.certified_type.document() == kind.document()
    assert restored.content.workflow.model_dump(mode="json") == workflow


def test_generic_runner_refuses_the_check_before_evaluation(monkeypatch, tmp_path):
    """A portable descriptor cannot authorize execution through the generic rule runner."""
    kind = CertifiedType.model_validate(type_document())
    spec = kind.templates()[1]
    monkeypatch.setattr(runtime.reviews, "authorize_submitter", lambda *args: None)
    monkeypatch.setattr(runtime.governance, "require_active", lambda *args: None)
    # Lane 9D's step guard takes the place of require_active for a run's version.
    monkeypatch.setattr(runtime.versions, "require_runnable", lambda *args: None)
    team, run_id = "synthetic-team", "synthetic-run"
    with closing(runtime.Studio(tmp_path / "runner.sqlite", fixtures=False)) as service:
        service.put(
            "run",
            run_id,
            team,
            {
                "id": run_id,
                "team": team,
                "release_id": "synthetic-release",
                "release_digest": "synthetic-digest",
                "status": "running",
                "next_node": "calculate",
            },
        )
        monkeypatch.setattr(
            service,
            "release",
            lambda *args: {
                "digest": "synthetic-digest",
                "material": {"spec": spec.model_dump(mode="json")},
            },
        )
        with pytest.raises(Denied, match="worker_fenced"):
            service.step(team, run_id, "calculate")
        writer = runtime.SynchronousRun(service, team, run_id)
        with pytest.raises(Denied, match="^guideline_operation_not_generic$") as denied:
            service.step(team, run_id, "calculate", local=writer)
    assert denied.value.status == 409
    assert "installed pricing runtime" in denied.value.message
