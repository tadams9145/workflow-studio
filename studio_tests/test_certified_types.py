"""A certified type is portable data, and one generic check enforces every type."""

import copy
import json
import pickle
import sys
from pathlib import Path
from typing import Any

import pytest
from workflow_studio_sdk import certified_types as types
from workflow_studio_sdk import validation as sdk_validation
from workflow_studio_sdk.bundles import BundleContent, WorkflowBundle
from workflow_studio_sdk.certified_types import CertifiedType, TypeUnavailable
from workflow_studio_sdk.contracts import ReleaseMaterial, Wire, Workflow, digest
from workflow_studio_server import fixtures, pricing_demo, pricing_validation, type_packs

from examples.supplier_approval.build_bundle import make_bundle
from studio_tests import sample_type
from studio_tests import test_pricing_validation as pricing_tests

PRICING = type_packs.get("pricing-review").descriptor
TICKETS = sample_type.TYPE
# What the server check answers today for each refused change, recorded so that its codes
# and words stay exactly as they are whichever code produces them later.
RECORDED = json.loads(
    (Path(__file__).parent / "fixtures" / "pricing_refusals.json").read_text(encoding="utf-8")
)
# The refused changes that act on the AI summary block, so need it to be present.
_NEEDS_SUMMARY = {
    "summary-into-condition",
    "summary-into-rules",
    "summary-into-save",
    "summary-into-review",
    "loop",
    "foreign-operation",
    "changed-model-inputs",
    "summary-before-rules",
}


def _dumped(issues: list[Any]) -> list[dict[str, Any]]:
    return [issue.model_dump() for issue in issues]


def _supplier_type() -> CertifiedType:
    """A type with no optional block, no rule and no AI draft, from the supplier example."""

    def role(name: str, label: str, kind: str, **more: Any) -> dict[str, Any]:
        return {
            "role": name,
            "node": name,
            "label": label,
            "detail": f"The {label} block.",
            "kind": kind,
            "connect": f"Connect the {label} block as the template shows.",
            "draft_use": "feed another block",
            **more,
        }

    return CertifiedType.model_validate(
        {
            "id": "supplier-approval",
            "version": 1,
            "label": "Supplier approval",
            "noun": "supplier approval",
            "roles": [
                role("lookup", "Supplier profile", "operation", operation="supplier.lookup.v1"),
                role("policy", "Regional checklist", "operation", operation="supplier.policy.v1"),
                role("review", "Review", "review"),
                role("save", "Save result", "publish"),
            ],
            "variants": [make_bundle().content.workflow.model_dump(mode="json")],
        }
    )


@pytest.mark.parametrize("include_summary", [True, False])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_pricing_review_fits_its_type_with_arbitrary_block_ids(include_summary, seed):
    data = pricing_tests._renamed(pricing_demo.workflow(include_summary=include_summary), seed)
    assert types.structure(Workflow.model_validate(data), PRICING) == []


_REFUSED = [
    (name, include_summary)
    for name in sorted(pricing_tests.REFUSALS)
    for include_summary in (True, False)
    if include_summary or name not in _NEEDS_SUMMARY
]


@pytest.mark.parametrize(("name", "include_summary"), _REFUSED)
def test_the_generic_check_agrees_exactly_with_the_pricing_check(name, include_summary):
    data = pricing_tests._renamed(pricing_demo.workflow(include_summary=include_summary), len(name))
    pricing_tests.REFUSALS[name][0](data)
    spec = Workflow.model_validate(data)
    expected = _dumped(pricing_validation.structure(spec))
    assert expected and _dumped(types.structure(spec, PRICING)) == expected


# The subworkflow and extension blocks went with lane 7A (BU-06).
@pytest.mark.parametrize("kind", ["logic"])
def test_custom_blocks_are_refused_exactly_as_the_pricing_check_refuses_them(kind):
    extra = pricing_demo.Node.model_construct(**pricing_tests._extra_block(kind)["nodes"][-1])
    base = pricing_demo.workflow()
    spec = Workflow.model_construct(**{**base.__dict__, "nodes": [*base.nodes, extra]})
    found = _dumped(types.structure(spec, PRICING))
    assert found == _dumped(pricing_validation.structure(spec))
    assert [item["code"] for item in found if item["node_id"] == "extra"] == [
        "pricing_block_forbidden"
    ]


def _outcome(call: Any, *args: Any) -> Any:
    try:
        return call(*args)
    except ValueError as error:
        return str(error)


@pytest.mark.parametrize("include_summary", [True, False])
def test_the_ai_draft_rules_agree_with_the_pricing_rules(include_summary):
    spec = pricing_demo.workflow(include_summary=include_summary)
    assert types.annotation_source(spec, PRICING) == sdk_validation.review_annotation(spec)
    review = next(node for node in spec.nodes if node.kind == "review")
    reviewed = {name: {"value": name} for name in review.bindings}
    origins = dict.fromkeys(reviewed, "derived")
    drafted = ({**reviewed, "ai_summary": "A draft."}, {**origins, "ai_summary": "ai_draft"})
    packets = [
        (reviewed, origins),
        drafted,
        ({**reviewed, "ai_summary": 7}, {**origins, "ai_summary": "ai_draft"}),
        ({**reviewed, "other": "text"}, {**origins, "other": "ai_draft"}),
        (reviewed, {**origins, next(iter(origins)): "ai_draft"}),
        (reviewed, {}),
    ]
    for fields, sources in packets:
        # The same result, or the same refusal in the same words.
        assert _outcome(types.saved_fields, spec, PRICING, fields, sources) == _outcome(
            sdk_validation.approved_result, spec, fields, sources
        )
    if include_summary:
        assert types.saved_fields(spec, PRICING, *drafted) == (reviewed, origins)
    else:
        assert _outcome(types.saved_fields, spec, PRICING, *drafted) == (
            "The reviewed fields do not match the pinned pricing review."
        )


def test_a_second_type_is_enforced_by_the_same_check_under_any_workflow_id():
    supplier = _supplier_type()
    data = pricing_tests._renamed(make_bundle().content.workflow, seed=5)
    data["id"] = "supplier-approval-emea"
    spec = Workflow.model_validate(data)
    assert types.structure(spec, supplier) == []

    pricing_tests._remove(kind="review")(data)
    missing = types.structure(Workflow.model_validate(data), supplier)
    assert "type_block_missing" in {issue.code for issue in missing}
    assert any("This supplier approval has no Review block." in i.message for i in missing)

    data = pricing_tests._renamed(make_bundle().content.workflow, seed=6)
    data["id"] = "vendor-checks-emea"
    stranger = pricing_tests._node(data, operation="supplier.policy.v1")
    stranger.update(operation="customer.lookup.v1", label="Something else")
    found = types.structure(Workflow.model_validate(data), supplier)
    (refused,) = [issue for issue in found if issue.code == "type_operation_forbidden"]
    assert refused.node_id == stranger["id"] and "'Something else'" in refused.message
    assert "the Supplier profile or the Regional checklist" in refused.message
    identifiers = {node["id"] for node in data["nodes"]} | {data["id"], "supplier.lookup.v1"}
    assert not any(name in issue.message for issue in found for name in identifiers)

    extra = pricing_tests._renamed(make_bundle().content.workflow, seed=7)
    extra["nodes"].append(
        {"id": "gate", "kind": "condition", "label": "A gate", "bindings": {}, "equals": "x"}
    )
    (unwanted,) = [
        issue
        for issue in types.structure(Workflow.model_validate(extra), supplier)
        if issue.node_id == "gate"
    ]
    assert unwanted.code == "type_block_forbidden" and "'A gate'" in unwanted.message


def test_a_rule_block_accepts_any_version_of_its_rule_and_no_other_rule():
    for version in (1, 2):
        spec = sample_type.workflow(version=version, workflow_id="tickets-emea")
        assert types.structure(spec, TICKETS) == []

    base = sample_type.workflow()
    spec = Workflow.model_construct(
        **{
            **base.__dict__,
            "nodes": [
                node.model_copy(update={"logic": node.logic.model_copy(update={"id": "other"})})
                if node.logic is not None
                else node
                for node in base.nodes
            ],
        }
    )
    codes = {issue.code for issue in types.structure(spec, TICKETS)}
    assert {"type_block_forbidden", "type_block_missing"} <= codes


def _two_optional_blocks() -> CertifiedType:
    """The ticket type with a second optional block that may not accompany the AI summary."""
    lookup = next(op for op in fixtures.operations() if op.id == "case.lookup.v1")
    data = TICKETS.model_dump(mode="json")
    data["id"] = "ticket-review-two"
    data["roles"].insert(
        0,
        {
            **data["roles"][0],
            "role": "lookup",
            "node": "lookup",
            "label": "Case lookup",
            "kind": "operation",
            "operation": lookup.id,
            "logic_id": None,
            "required": False,
        },
    )
    with_lookup = sample_type.workflow(include_summary=False).model_dump(mode="json")
    with_lookup["nodes"].insert(
        0,
        {
            "id": "lookup",
            "kind": "operation",
            "label": "Read the case",
            "operation": lookup.id,
            "bindings": {"case_id": {"source": "input", "field": "severity"}},
        },
    )
    with_lookup["edges"].insert(0, {"source": "lookup", "target": "calculate"})
    data["variants"].append(with_lookup)
    return CertifiedType.model_validate(data)


def test_optional_blocks_no_variant_combines_are_refused_by_name():
    kind = _two_optional_blocks()
    both = kind.variants[2].model_dump(mode="json")
    summary = next(n for n in kind.variants[0].nodes if n.id == "summary").model_dump(mode="json")
    both["nodes"].append(summary)
    both["edges"] = [
        {"source": "lookup", "target": "calculate"},
        {"source": "calculate", "target": "summary"},
        {"source": "summary", "target": "review"},
        {"source": "review", "target": "publish", "port": "approved"},
    ]
    found = types.structure(Workflow.model_validate(both), kind)
    (refused,) = [issue for issue in found if issue.code == "type_block_combination"]
    assert "cannot use this combination of optional blocks" in refused.message
    assert "accepts the AI summary, no optional block or the Case lookup" in refused.message
    for variant in kind.variants:
        assert types.structure(variant, kind) == []


def _pricing_data() -> dict[str, Any]:
    return PRICING.model_dump(mode="json")


def _second_condition(data: dict[str, Any]) -> None:
    data["roles"].append({**data["roles"][0], "role": "again", "node": "again"})


def _no_review_role(data: dict[str, Any]) -> None:
    data["roles"] = [role for role in data["roles"] if role["kind"] != "review"]


def _draft_read_by_a_block(data: dict[str, Any]) -> None:
    for node in data["variants"][0]["nodes"]:
        if node["kind"] in ("review", "publish"):
            node["bindings"]["draft_text"] = {"source": "summary", "field": "summary", "path": []}


def _draft_not_before_the_review(data: dict[str, Any]) -> None:
    for edge in data["variants"][0]["edges"]:
        if edge["target"] == "summary":
            edge["target"] = "review"


def _save_reachable_without_review(data: dict[str, Any]) -> None:
    for edge in data["variants"][1]["edges"]:
        if (edge["source"], edge["port"]) == ("opa", "no"):
            edge["target"] = "publish"


def _two_blocks_with_one_id(data: dict[str, Any]) -> None:
    data["variants"][1]["nodes"].append(dict(data["variants"][1]["nodes"][0]))


def _reserved_packet_field(data: dict[str, Any]) -> None:
    for node in data["variants"][1]["nodes"]:
        if node["kind"] in ("review", "publish"):
            node["bindings"]["ai_summary"] = dict(node["bindings"]["note"])


def _different_request_fields(data: dict[str, Any]) -> None:
    data["variants"][1]["inputs"][0]["required"] = False


def _another_workflow_id(data: dict[str, Any]) -> None:
    data["variants"][1]["id"] = "some-other-workflow"


def _optional_review(data: dict[str, Any]) -> None:
    next(role for role in data["roles"] if role["kind"] == "review")["required"] = False


def _optional_block_in_no_variant(data: dict[str, Any]) -> None:
    del data["variants"][0]


def _optional_block_in_every_variant(data: dict[str, Any]) -> None:
    del data["variants"][1]


def _roles_in_no_fixed_order(data: dict[str, Any]) -> None:
    data["roles"] = {role["role"]: role for role in data["roles"]}.values()


def _condition_that_reads_nothing(data: dict[str, Any]) -> None:
    next(n for n in data["variants"][1]["nodes"] if n["kind"] == "condition")["bindings"] = {}


@pytest.mark.parametrize(
    "change",
    [
        _second_condition,
        _no_review_role,
        _draft_read_by_a_block,
        _draft_not_before_the_review,
        _save_reachable_without_review,
        _two_blocks_with_one_id,
        _reserved_packet_field,
        _different_request_fields,
        _another_workflow_id,
        _optional_review,
        _optional_block_in_no_variant,
        _optional_block_in_every_variant,
        _roles_in_no_fixed_order,
        _condition_that_reads_nothing,
    ],
)
def test_a_type_that_breaks_the_certified_policy_cannot_be_defined(change):
    data = _pricing_data()
    assert CertifiedType.model_validate(data).pin() == PRICING.pin()
    change(data)
    with pytest.raises(ValueError):
        CertifiedType.model_validate(data)


def test_a_type_s_pin_changes_with_any_part_of_its_definition_and_the_type_cannot_be_edited():
    data = _pricing_data()
    data["roles"][0]["connect"] = "Connect it differently."
    changed = CertifiedType.model_validate(data).pin()
    assert (changed.id, changed.version) == (PRICING.pin().id, PRICING.pin().version)
    assert changed.digest != PRICING.pin().digest == digest(PRICING)
    with pytest.raises(ValueError):
        PRICING.noun = "something else"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        PRICING.roles.append(PRICING.roles[0])  # type: ignore[attr-defined]


def test_the_operations_behind_a_type_are_held_to_its_ai_policy():
    catalog = {op.id: op for op in pricing_demo.operations()}
    assert types.check_parts(PRICING, catalog) == []
    assert types.draft_output(catalog[pricing_demo.MODEL_OPERATION]) == "summary"

    unmarked = _pricing_data()
    next(role for role in unmarked["roles"] if role["ai_draft"])["ai_draft"] = False
    (issue,) = types.check_parts(CertifiedType.model_validate(unmarked), catalog)
    assert issue.code == "pricing_part_origin" and "AI summary" in issue.message
    assert "model.summary.v1" not in issue.message

    # The block marked as the AI draft must run an operation that really writes one.
    plain = sample_type.MODEL.model_copy(update={"connection": "snowflake-fixture"})
    (issue,) = types.check_parts(TICKETS, {plain.id: plain})
    assert issue.code == "type_part_origin" and "AI summary" in issue.message

    supplier_catalog = {op.id: op for op in make_bundle().content.operations}
    assert types.check_parts(_supplier_type(), supplier_catalog) == []
    with pytest.raises(ValueError):
        types.draft_output(supplier_catalog["supplier.policy.v1"])


def test_a_workflow_belongs_to_a_type_by_its_pin_or_by_a_reserved_id():
    supplier = _supplier_type()
    known = [PRICING, supplier, TICKETS]
    plain = make_bundle().content.workflow
    assert types.applicable(plain, known) is None
    assert types.applicable(pricing_demo.workflow(), known) is PRICING

    pinned = Workflow.model_validate(
        {**plain.model_dump(mode="json"), "certified_type": supplier.pin().model_dump()}
    )
    assert types.applicable(pinned, known) is supplier
    with pytest.raises(TypeUnavailable):
        types.applicable(pinned, [PRICING])  # an unknown type is refused, never ignored

    stale = supplier.pin().model_copy(update={"digest": "0" * 64})
    with pytest.raises(TypeUnavailable):
        types.applicable(pinned.model_copy(update={"certified_type": stale}), known)

    mislabelled = Workflow.model_validate(
        {
            **pricing_demo.workflow().model_dump(mode="json"),
            "certified_type": supplier.pin().model_dump(),
        }
    )
    with pytest.raises(TypeUnavailable):
        types.applicable(mislabelled, known)  # the reserved ID belongs to another type

    elsewhere = Workflow.model_validate(
        {**plain.model_dump(mode="json"), "certified_type": PRICING.pin().model_dump()}
    )
    with pytest.raises(TypeUnavailable):
        types.applicable(elsewhere, known)  # the pricing type accepts one workflow ID only

    rival = _pricing_data()
    rival["id"] = "another-pricing-type"
    with pytest.raises(TypeUnavailable):  # two types may not reserve one workflow ID
        types.applicable(pricing_demo.workflow(), [PRICING, CertifiedType.model_validate(rival)])


def _recorded(name: str, include_summary: bool) -> tuple[Workflow, list[dict[str, Any]]]:
    data = pricing_tests._renamed(pricing_demo.workflow(include_summary=include_summary), 3)
    pricing_tests.REFUSALS[name][0](data)
    key = f"{name}|{'with' if include_summary else 'without'}-summary"
    return Workflow.model_validate(data), RECORDED[key]


@pytest.mark.parametrize(("name", "include_summary"), _REFUSED)
def test_the_server_check_still_answers_each_refused_change_in_the_recorded_words(
    name, include_summary
):
    from workflow_studio_server.validation import validate as server_validate

    spec, recorded = _recorded(name, include_summary)
    assert recorded and _dumped(server_validate(spec, pricing_tests.CATALOG)) == recorded


class _Carrier(Wire):
    """Any model that holds a type as a field, as a bundle or a release will."""

    kind: CertifiedType


def test_nothing_done_to_a_type_after_it_is_defined_changes_what_it_accepts():
    kind = CertifiedType.model_validate(_pricing_data())
    before = kind.pin()
    original = pricing_demo.workflow()
    # Neither the fields nor a copy of the accepted graphs is the definition.
    kind.variants[0].nodes[0].equals = "something else"
    kind.templates()[0].nodes[0].equals = "something else"
    assert kind.pin() == before == PRICING.pin()
    assert types.structure(original, kind) == []
    assert [issue.code for issue in types.structure(kind.variants[0], kind)] == [
        "pricing_block_settings"
    ]
    # Every way of carrying the type on carries the definition as it was validated.
    carried = [
        CertifiedType.model_validate(kind),
        CertifiedType.model_validate(kind.document()),
        _Carrier(kind=kind).kind,
        _Carrier.model_validate({"kind": kind}).kind,
        kind.model_copy(deep=True),
        copy.deepcopy(kind),
        pickle.loads(pickle.dumps(kind)),
    ]
    for other in carried:
        assert other.pin() == before and types.structure(original, other) == []
    assert kind.model_copy(deep=True) is not kind and kind.model_copy() is kind

    renamed = PRICING.model_copy(update={"noun": "price review"})
    assert renamed.pin() != PRICING.pin() and renamed.pin().digest == digest(renamed)


def _named(data: dict[str, Any], node: str, old: str, new: str, *, source: bool) -> None:
    for item in data["variants"][1]["nodes"]:
        if item["id"] == node and source:
            item["bindings"][old]["field"] = new
        elif item["id"] == node:
            item["bindings"][new] = item["bindings"].pop(old)


def test_a_variant_cannot_map_a_name_no_operation_could_declare():
    reserved = _pricing_data()
    _named(reserved, "review", "route", "route", source=True)
    review = next(n for n in reserved["variants"][1]["nodes"] if n["id"] == "review")
    review["bindings"]["route"]["field"] = "constructor"
    with pytest.raises(ValueError):
        CertifiedType.model_validate(reserved)

    malformed = _pricing_data()
    _named(malformed, "assess", "dossier", "not a field", source=False)
    with pytest.raises(ValueError):
        CertifiedType.model_validate(malformed)


def test_one_definition_given_twice_is_still_one_type():
    again = CertifiedType.model_validate(PRICING.document())
    assert again is not PRICING and again.pin() == PRICING.pin()
    assert types.applicable(pricing_demo.workflow(), [PRICING, again]) is not None


def test_a_workflow_that_lacks_every_optional_block_a_type_needs_is_told_what_to_add():
    data = _two_optional_blocks().document()
    del data["variants"][1]  # every accepted graph now has the lookup or the AI summary
    kind = CertifiedType.model_validate(data)
    neither = sample_type.workflow(include_summary=False)
    (refused,) = [
        issue for issue in types.structure(neither, kind) if issue.code.endswith("combination")
    ]
    assert "It accepts the AI summary or the Case lookup." in refused.message


def test_an_ai_draft_operation_always_returns_exactly_one_text_field():
    model = sample_type.MODEL
    assert types.draft_output(model) == "brief"
    optional = model.model_dump(mode="json")
    optional.update(schema_version=2, fixture_response={})
    optional["outputs"][0]["required"] = False
    with pytest.raises(ValueError):  # a model operation of its own must be a draft to exist
        type(model).model_validate(optional)
    # One that got past that check is still caught where a type's parts are held to its policy.
    output = model.outputs[0].model_copy(update={"required": False})
    sometimes = model.model_copy(update={"outputs": [output]})
    with pytest.raises(ValueError):
        types.draft_output(sometimes)
    assert [issue.code for issue in types.check_parts(TICKETS, {model.id: sometimes})] == [
        "type_part_origin"
    ]


# What the rest of the product still has to do with these interfaces. Each test below
# states one requirement and is expected to fail until that requirement is met.


def test_a_workflow_keeps_its_type_pin_through_every_form_it_is_stored_in():
    plain = make_bundle().content.workflow
    before = plain.model_dump(mode="json")
    assert "certified_type" not in before and digest(plain) == digest(before)
    pin = TICKETS.pin()
    pinned = Workflow.model_validate_json(json.dumps(sample_type.pinned_document()))
    assert pinned.certified_type == pin
    again = Workflow.model_validate_json(json.dumps(pinned.model_dump(mode="json")))
    assert again.certified_type == pin and digest(again) == digest(pinned)
    assert digest(pinned) != digest(sample_type.workflow())
    assert "certified_type" not in Workflow.model_validate(before).model_dump(mode="json")
    assert types.applicable(pinned, [PRICING, TICKETS]) is TICKETS


def test_the_sdk_check_refuses_each_certified_workflow_in_the_recorded_words():
    catalog = pricing_tests.CATALOG
    for include_summary in (True, False):
        accepted = pricing_demo.workflow(include_summary=include_summary)
        assert sdk_validation.validate(accepted, catalog) == []
    for name, include_summary in _REFUSED:
        spec, recorded = _recorded(name, include_summary)
        assert _dumped(sdk_validation.validate(spec, catalog)) == recorded, name
    # A pinned workflow of a second type, checked against the definition carried with it.
    tickets = {sample_type.MODEL.id: sample_type.MODEL}
    document = sample_type.pinned_document()
    accepted = Workflow.model_validate(document)
    assert sdk_validation.validate(accepted, tickets, types=[TICKETS]) == []
    document["nodes"] = [node for node in document["nodes"] if node["kind"] != "review"]
    document["edges"] = [edge for edge in document["edges"] if "review" not in edge.values()]
    refused = sdk_validation.validate(Workflow.model_validate(document), tickets, types=[TICKETS])
    assert "type_block_missing" in {issue.code for issue in refused}
    unknown = sdk_validation.validate(accepted, tickets, types=[])
    assert [issue.code for issue in unknown] == ["certified_type_unavailable"]


def test_the_sdk_ships_every_type_that_reserves_a_workflow_id_without_the_studio(monkeypatch):
    offered = {
        pack.descriptor.workflow_id: pack.descriptor.pin()
        for pack in type_packs.packs()
        if pack.descriptor.workflow_id
    }
    assert pricing_demo.WORKFLOW_ID in offered
    types._shipped.cache_clear()
    with monkeypatch.context() as without_studio:
        # An SDK installed on its own has no Studio to read the definitions from.
        for name in [
            name for name in sys.modules if name.split(".")[0] == "workflow_studio_server"
        ]:
            without_studio.setitem(sys.modules, name, None)
        shipped = {kind.workflow_id: kind.pin() for kind in types.builtin()}
    assert shipped == offered


def test_a_bundle_and_a_release_carry_the_exact_type_of_a_pinned_workflow():
    carried = TICKETS.document()
    workflow = sample_type.pinned_document()
    operations = [sample_type.MODEL.model_dump(mode="json")]
    content = {"workflow": workflow, "operations": operations, "certified_type": carried}
    bundle = BundleContent.model_validate_json(json.dumps(content))
    assert bundle.model_dump(mode="json")["certified_type"] == carried
    material = {
        "spec": workflow,
        "operations": {operation["id"]: operation for operation in operations},
        "team": "lab",
        "certified_type": carried,
    }
    assert ReleaseMaterial.model_validate(material).model_dump(mode="json")["certified_type"] == (
        carried
    )
    other = {**carried, "noun": "something else"}
    for wrong in ({**content, "certified_type": other}, {**content, "certified_type": None}):
        with pytest.raises(ValueError):  # a different definition, or none, is refused
            BundleContent.model_validate_json(json.dumps(wrong))
    unpinned = make_bundle()
    assert WorkflowBundle.load(unpinned.dumps()).digest == unpinned.digest
    with pytest.raises(ValueError):  # a definition with no pinned workflow is refused
        BundleContent.model_validate(
            {**unpinned.content.model_dump(mode="json"), "certified_type": carried}
        )
