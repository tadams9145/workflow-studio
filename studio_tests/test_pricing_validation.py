"""The pricing-review type is pinned by structure on the server, whatever the block IDs are."""

import random
from typing import Any

import pytest
from workflow_studio_sdk.contracts import Workflow, digest
from workflow_studio_sdk.validation import validate as sdk_validate
from workflow_studio_server import (
    finance,
    finance_domain,
    fixtures,
    pricing_demo,
    pricing_validation,
)
from workflow_studio_server.contracts import Denied, Operation
from workflow_studio_server.validation import validate

CATALOG = {op.id: op for op in pricing_demo.operations()}


def _renamed(spec: Workflow, seed: int = 7) -> dict[str, Any]:
    """Return the same review as the canvas would save it: random block IDs, any order."""
    rng = random.Random(seed)
    data = spec.model_dump(mode="json")
    names = {node["id"]: f"node-{rng.randrange(16**8):08x}" for node in data["nodes"]}
    for node in data["nodes"]:
        node["id"] = names[node["id"]]
        node["label"] = f"Block {rng.randrange(1000)}"
        node["position"] = {"x": rng.randrange(900), "y": rng.randrange(500)}
        for binding in node["bindings"].values():
            binding["source"] = names.get(binding["source"], binding["source"])
    for edge in data["edges"]:
        edge["source"], edge["target"] = names[edge["source"]], names[edge["target"]]
    rng.shuffle(data["nodes"])
    rng.shuffle(data["edges"])
    return data


def _node(data: dict[str, Any], *, kind: str | None = None, operation: str | None = None) -> Any:
    return next(
        node
        for node in data["nodes"]
        if (kind is None or node["kind"] == kind)
        and (operation is None or node.get("operation") == operation)
    )


def _issues(data: dict[str, Any], catalog: dict[str, Operation] | None = None) -> list[Any]:
    return validate(Workflow.model_validate(data), CATALOG if catalog is None else catalog)


def _codes(data: dict[str, Any], catalog: dict[str, Operation] | None = None) -> set[str]:
    return {issue.code for issue in _issues(data, catalog)}


def _pinned(data: dict[str, Any]) -> dict[str, Any] | None:
    spec = Workflow.model_validate(data)
    ops = {n.operation: CATALOG[n.operation].model_dump() for n in spec.nodes if n.operation}
    return finance.release_pin(spec, ops)


@pytest.mark.parametrize("include_summary", [True, False])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_review_validates_and_pins_with_arbitrary_block_ids(include_summary, seed):
    data = _renamed(pricing_demo.workflow(include_summary=include_summary), seed)
    assert _issues(data) == []
    pin = _pinned(data)
    assert pin is not None and pin["evaluator_digest"] == finance_domain.EVALUATOR_DIGEST
    assert set(pin["operation_digests"]) == {n["operation"] for n in data["nodes"]} - {None}


def test_the_demo_identity_is_shared_and_both_ids_are_protected():
    assert finance.DEMO_WORKFLOW_ID == pricing_demo.WORKFLOW_ID
    assert finance.MODEL_OPERATION == pricing_demo.MODEL_OPERATION
    assert finance.WORKFLOW_IDS == {"finance-acr-business-v1", "finance-acr-demo-v1"}
    assert all(finance.protected_id(name) for name in finance.WORKFLOW_IDS)
    assert not finance.protected_id("service-brief")
    assert finance.protected(pricing_demo.workflow()) and finance.protected(
        pricing_demo.workflow(include_summary=False)
    )
    assert not pricing_validation.applies(finance_domain.business_workflow())
    assert not pricing_validation.applies(fixtures.template())
    assert validate(fixtures.template(), {op.id: op for op in fixtures.operations()}) == []


def test_the_original_keeps_its_exact_pin_and_refuses_everything_else():
    original = finance_domain.business_workflow()
    ops = {op.id: op.model_dump() for op in finance_domain.business_operations()}
    pin = finance.release_pin(original, ops)
    assert pin is not None
    assert pin["workflow_execution_digest"] == finance_domain.workflow_execution_digest(original)
    refused = [
        # The original is pinned with its block IDs, and it has no model step.
        (Workflow.model_validate({**_renamed(original), "id": original.id}), ops),
        (
            Workflow.model_validate({**pricing_demo.workflow().model_dump(), "id": original.id}),
            {key: value.model_dump() for key, value in CATALOG.items()},
        ),
        # An unknown workflow may not use the protected operations.
        (Workflow.model_validate({**original.model_dump(), "id": "finance-acr-copy-v1"}), ops),
        (
            Workflow.model_validate(
                {**pricing_demo.workflow().model_dump(), "id": "finance-acr-copy-v1"}
            ),
            {key: value.model_dump() for key, value in CATALOG.items()},
        ),
    ]
    for spec, parts in refused:
        with pytest.raises(Denied) as denied:
            finance.release_pin(spec, parts)
        assert denied.value.code == "finance_release_untrusted"


def test_the_demo_pin_requires_the_exact_operation_documents():
    spec = pricing_demo.workflow()
    exact = {key: value.model_dump() for key, value in CATALOG.items()}
    changed = {
        **exact,
        "model.summary.v1": {**exact["model.summary.v1"], "description": "A different contract."},
    }
    extra = {**exact, "case.lookup.v1": fixtures.operations()[0].model_dump()}
    missing = {key: value for key, value in exact.items() if key != "model.summary.v1"}
    for parts in (changed, extra, missing):
        with pytest.raises(Denied) as denied:
            finance.release_pin(spec, parts)
        assert denied.value.code == "finance_release_untrusted"
    plain = pricing_demo.workflow(include_summary=False)
    with pytest.raises(Denied):
        finance.release_pin(plain, exact)
    assert finance.release_pin(plain, missing) is not None


def _wire_summary_into(target: dict[str, Any], data: dict[str, Any], field: str) -> None:
    summary = _node(data, operation="model.summary.v1")
    target["bindings"][field] = {"source": summary["id"], "field": "summary"}


def _summary_into_condition(data):
    _wire_summary_into(_node(data, kind="condition"), data, "value")


def _summary_into_rules(data):
    _wire_summary_into(_node(data, operation=finance_domain.ASSESS_OPERATION), data, "dossier")


def _summary_into_save(data):
    save = _node(data, kind="publish")
    save["bindings"].pop("note")
    _wire_summary_into(save, data, "ai_summary")


def _summary_into_review(data):
    review = _node(data, kind="review")
    review["bindings"].pop("note")
    _wire_summary_into(review, data, "ai_summary")


def _second_review(data):
    first, save = _node(data, kind="review"), _node(data, kind="publish")
    second = {**first, "id": "second-review", "label": "Second opinion"}
    data["nodes"].append(second)
    for edge in data["edges"]:
        if edge["source"] == first["id"]:
            edge["target"] = second["id"]
    data["edges"].append({"source": second["id"], "port": "approved", "target": save["id"]})


def _loop(data):
    rules = _node(data, operation=finance_domain.ASSESS_OPERATION)
    summary = _node(data, operation="model.summary.v1")
    data["edges"].append({"source": summary["id"], "port": "next", "target": rules["id"]})


def _remove(kind=None, operation=None):
    def change(data):
        gone = _node(data, kind=kind, operation=operation)
        data["nodes"].remove(gone)
        data["edges"] = [e for e in data["edges"] if gone["id"] not in (e["source"], e["target"])]

    return change


def _foreign_operation(data):
    summary = _node(data, operation="model.summary.v1")
    summary.update(
        operation="customer.lookup.v1",
        bindings={"customer_id": {"source": "input", "field": "dossier", "path": ["acr_id"]}},
    )


def _changed_condition(data):
    _node(data, kind="condition")["equals"] = "none"


def _changed_model_inputs(data):
    summary = _node(data, operation="model.summary.v1")
    summary["bindings"]["description"]["path"] = ["agreement_id"]


def _swapped_exits(data):
    condition = _node(data, kind="condition")
    for edge in data["edges"]:
        if edge["source"] == condition["id"]:
            edge["port"] = "no" if edge["port"] == "yes" else "yes"


def _summary_before_rules(data):
    rules = _node(data, operation=finance_domain.ASSESS_OPERATION)
    summary = _node(data, operation="model.summary.v1")
    review = _node(data, kind="review")
    for edge in data["edges"]:
        if edge["target"] == rules["id"]:
            edge["target"] = summary["id"]
        elif edge["source"] == rules["id"]:
            edge["source"], edge["target"] = summary["id"], rules["id"]
        elif edge["source"] == summary["id"]:
            edge["source"], edge["target"] = rules["id"], review["id"]


def _save_drops_a_reviewed_field(data):
    _node(data, kind="publish")["bindings"].pop("note")
    _node(data, kind="review")["bindings"].pop("note")


def _changed_inputs(data):
    data["inputs"][0]["required"] = False


REFUSALS = {
    "summary-into-condition": (_summary_into_condition, "draft_authority", "condition"),
    "summary-into-rules": (_summary_into_rules, "draft_authority", "assess"),
    "summary-into-save": (_summary_into_save, "draft_authority", "publish"),
    "summary-into-review": (_summary_into_review, "draft_authority", "review"),
    "second-review": (_second_review, "pricing_block_duplicate", "second-review"),
    "loop": (_loop, "cycle", "summary"),
    "no-condition": (_remove(kind="condition"), "pricing_block_missing", None),
    "no-in-flight-check": (
        _remove(operation=finance_domain.OPA_OPERATION),
        "pricing_block_missing",
        None,
    ),
    "no-rules": (_remove(operation=finance_domain.ASSESS_OPERATION), "pricing_block_missing", None),
    "no-review": (_remove(kind="review"), "pricing_block_missing", None),
    "no-save": (_remove(kind="publish"), "pricing_block_missing", None),
    "foreign-operation": (_foreign_operation, "pricing_operation_forbidden", "summary"),
    "changed-condition": (_changed_condition, "pricing_block_settings", "condition"),
    "changed-model-inputs": (_changed_model_inputs, "pricing_block_settings", "summary"),
    "swapped-exits": (_swapped_exits, "pricing_connection", "condition"),
    "summary-before-rules": (_summary_before_rules, "pricing_connection", None),
    "save-drops-a-field": (_save_drops_a_reviewed_field, "pricing_block_settings", "publish"),
    "changed-inputs": (_changed_inputs, "pricing_inputs", None),
}
ROLES = {
    "condition": {"kind": "condition"},
    "assess": {"operation": finance_domain.ASSESS_OPERATION},
    "publish": {"kind": "publish"},
    "review": {"kind": "review"},
    "summary": {"operation": "model.summary.v1"},
}


@pytest.mark.parametrize("name", sorted(REFUSALS))
def test_each_forbidden_change_is_refused_on_its_block_and_cannot_be_released(name):
    change, code, role = REFUSALS[name]
    data = _renamed(pricing_demo.workflow(), seed=len(name))
    where = None
    if role in ROLES:
        where = _node(data, **ROLES[role])["id"]
    change(data)
    if role in ("second-review",):
        where = role
    if name == "foreign-operation":
        where = _node(data, operation="customer.lookup.v1")["id"]
    catalog = {**CATALOG, **{op.id: op for op in fixtures.operations()}}
    found = [issue for issue in _issues(data, catalog) if issue.code == code]
    assert found, (name, _codes(data, catalog))
    if where is not None:
        assert where in {issue.node_id for issue in found}, (name, found)
    internal = {node["id"] for node in data["nodes"]} | set(catalog) | {data["id"]}
    for issue in found:
        # Plain words: the block, the rule and one way to fix it.
        assert len(issue.message.split(". ")) >= 2 and issue.message.endswith(".")
        if issue.node_id is not None:
            label = next(n["label"] for n in data["nodes"] if n["id"] == issue.node_id)
            assert f"'{label}'" in issue.message
    for issue in _issues(data, catalog):
        # No refusal shows an internal identifier.
        assert not any(identifier in issue.message for identifier in internal), issue
    spec = Workflow.model_validate(data)
    with pytest.raises(Denied) as denied:
        finance.release_pin(
            spec,
            {n.operation: catalog[n.operation].model_dump() for n in spec.nodes if n.operation},
        )
    assert denied.value.code == "finance_release_untrusted"


def test_messages_name_the_block_by_its_label():
    data = pricing_demo.workflow().model_dump(mode="json")
    _node(data, kind="publish")["label"] = "Save the decision"
    _summary_into_save(data)
    (issue,) = [i for i in _issues(data) if i.code == "draft_authority"]
    assert "Save the decision" in issue.message and issue.node_id == "publish"
    assert issue.field == "ai_summary"


def _extra_block(kind: str) -> dict[str, Any]:
    """A schema-4 block of a kind the pricing review never accepts, sent straight to the API."""
    data = pricing_demo.workflow().model_dump(mode="json")
    block: dict[str, Any] = {
        "id": "extra",
        "kind": kind,
        "label": "My own step",
        "bindings": {},
        "position": {"x": 0, "y": 0},
    }
    data["nodes"].append(block)
    return data


# The subworkflow and extension blocks went with lane 7A (BU-06).
@pytest.mark.parametrize("kind", ["logic"])
def test_custom_logic_is_refused_for_this_type_only(kind):
    data = _extra_block(kind)
    spec = Workflow.model_construct(
        **{
            **pricing_demo.workflow().__dict__,
            "nodes": [
                *pricing_demo.workflow().nodes,
                pricing_demo.Node.model_construct(**data["nodes"][-1]),
            ],
        }
    )
    found = [i for i in pricing_validation.structure(spec) if i.code == "pricing_block_forbidden"]
    assert [i.node_id for i in found] == ["extra"] and "My own step" in found[0].message


def test_an_unapproved_operation_stays_refused_and_an_approved_stranger_is_still_not_accepted():
    data = pricing_demo.workflow().model_dump(mode="json")
    own = Operation.model_validate(
        {
            "schema_version": 2,
            "id": "analyst.note.v1",
            "label": "My note",
            "connection": "synthetic-fixture",
            "inputs": [{"name": "description", "type": "string"}],
            "outputs": [{"name": "summary", "type": "string"}],
            "example_input": {"description": "Synthetic."},
            "fixture_response": {"summary": "Synthetic."},
        }
    )
    summary = _node(data, operation="model.summary.v1")
    summary.update(operation=own.id)
    summary["bindings"].pop("customer_name")
    # Until the release owner approves it the operation is not in the team's catalog.
    assert "operation_unavailable" in _codes(data)
    assert "pricing_operation_forbidden" in _codes(data, {**CATALOG, own.id: own})


def test_the_sdk_validator_refuses_a_draft_in_a_save_for_this_type_only():
    data = pricing_demo.workflow().model_dump(mode="json")
    _summary_into_save(data)
    _summary_into_review(data)
    pricing = sdk_validate(Workflow.model_validate(data), CATALOG)
    assert {(i.code, i.node_id) for i in pricing} == {
        ("draft_authority", "publish"),
        ("draft_authority", "review"),
    }
    other = Workflow.model_validate({**data, "id": "another-review"})
    assert sdk_validate(other, CATALOG) == []
    assert sdk_validate(fixtures.template(), {op.id: op for op in fixtures.operations()}) == []


def test_structure_is_stable_for_labels_positions_and_review_timing_only():
    spec = pricing_demo.workflow()
    data = spec.model_dump(mode="json")
    _node(data, kind="review")["review"]["expires_after_seconds"] = 900
    data["name"], data["description"] = "Renamed", "Any description."
    assert _issues(data) == [] and _pinned(data) is not None
    # The stored pin still covers this exact release, including its block IDs.
    assert (
        _pinned(data)["workflow_execution_digest"]
        != _pinned(spec.model_dump(mode="json"))["workflow_execution_digest"]
    )
    assert digest(pricing_validation.canonical(Workflow.model_validate(_renamed(spec)))) == digest(
        pricing_validation.canonical(spec)
    )
