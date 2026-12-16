"""One SDK check applies the ordinary graph rules and the rules of the governing certified type."""

import json
from typing import Any

import pytest
import workflow_studio_sdk
from workflow_studio_sdk import certified_types as types
from workflow_studio_sdk import validation as sdk_validation
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.contracts import Issue, Operation, Workflow
from workflow_studio_server import fixtures, pricing_demo, type_packs
from workflow_studio_server.validation import validate as server_validate

from examples.supplier_approval.build_bundle import make_bundle
from studio_tests import sample_type
from studio_tests import test_certified_types as type_tests
from studio_tests import test_pricing_validation as pricing_tests

PRICING = type_packs.get("pricing-review").descriptor
TICKETS = sample_type.TYPE
CATALOG = pricing_tests.CATALOG
WIDER = {**CATALOG, **{op.id: op for op in fixtures.operations()}}
PARTS = {sample_type.MODEL.id: sample_type.MODEL}
RULE = sample_type.rule(1)
APPROVED = {(RULE.id, RULE.version): RULE.digest}


def _dumped(issues: list[Issue]) -> list[dict[str, Any]]:
    return [issue.model_dump() for issue in issues]


def _codes(issues: list[Issue]) -> list[str]:
    return [issue.code for issue in issues]


def _ticket(change: Any = None, **options: Any) -> Workflow:
    document = sample_type.pinned_document(**options)
    if change is not None:
        change(document)
    return Workflow.model_validate(document)


def _check(spec: Workflow, parts: dict[str, Operation] | None = None, **more: Any) -> list[Issue]:
    return sdk_validation.validate(spec, PARTS if parts is None else parts, types=[TICKETS], **more)


# The pricing review: the SDK check answers what the server check answers.


@pytest.mark.parametrize("include_summary", [True, False])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_sdk_check_and_the_server_check_accept_both_pricing_variants(include_summary, seed):
    data = pricing_tests._renamed(pricing_demo.workflow(include_summary=include_summary), seed)
    spec = Workflow.model_validate(data)
    assert sdk_validation.validate(spec, CATALOG) == server_validate(spec, CATALOG) == []
    assert sdk_validation.validate(spec, WIDER) == server_validate(spec, WIDER) == []


@pytest.mark.parametrize(("name", "include_summary"), type_tests._REFUSED)
def test_the_sdk_check_and_the_server_check_agree_on_every_recorded_refusal(name, include_summary):
    spec, recorded = type_tests._recorded(name, include_summary)
    found = _dumped(sdk_validation.validate(spec, CATALOG))
    assert recorded and found == recorded == _dumped(server_validate(spec, CATALOG))


@pytest.mark.parametrize(("name", "include_summary"), type_tests._REFUSED)
@pytest.mark.parametrize("seed", [2, 9])
def test_the_two_checks_agree_whatever_the_block_ids_and_the_catalog_are(
    name, include_summary, seed
):
    data = pricing_tests._renamed(pricing_demo.workflow(include_summary=include_summary), seed)
    pricing_tests.REFUSALS[name][0](data)
    spec = Workflow.model_validate(data)
    for catalog in (CATALOG, WIDER, {}):
        found = _dumped(sdk_validation.validate(spec, catalog))
        assert found and found == _dumped(server_validate(spec, catalog))


def test_the_two_checks_agree_on_an_operation_that_is_not_approved_and_on_one_that_is():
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
    summary = pricing_tests._node(data, operation="model.summary.v1")
    summary.update(operation=own.id)
    summary["bindings"].pop("customer_name")
    spec = Workflow.model_validate(data)
    unapproved = sdk_validation.validate(spec, CATALOG)
    assert _dumped(unapproved) == _dumped(server_validate(spec, CATALOG))
    assert "operation_unavailable" in _codes(unapproved)
    assert "pricing_operation_forbidden" not in _codes(unapproved)
    (reworded,) = [issue for issue in unapproved if issue.code == "operation_unavailable"]
    assert reworded.node_id == summary["id"] and reworded.message == (
        f"'{summary['label']}' uses an operation that has not been approved in this workspace. "
        "Remove this block or choose an approved pricing operation."
    )
    approved = sdk_validation.validate(spec, {**CATALOG, own.id: own})
    assert _dumped(approved) == _dumped(server_validate(spec, {**CATALOG, own.id: own}))
    assert "pricing_operation_forbidden" in _codes(approved)
    assert "operation_unavailable" not in _codes(approved)


# The same combination under another type's prefix, noun and workflow ID.


def _price_check() -> CertifiedType:
    """The pricing review's blocks and graphs as a type with its own words and no reserved ID."""
    document = PRICING.document()
    document.update(id="price-check", noun="price check", code_prefix="price", workflow_id=None)
    for variant in document["variants"]:
        variant["id"] = "price-check"
    return CertifiedType.model_validate(document)


def _in_its_own_words(recorded: list[dict[str, Any]]) -> list[dict[str, Any]]:
    text = json.dumps(recorded)
    for old, new in (
        ('"pricing_', '"price_'),
        ("pricing-review", "price-check"),
        ("pricing review", "price check"),
        ("approved pricing operation", "approved price operation"),
    ):
        text = text.replace(old, new)
    assert "pricing" not in text
    restated: list[dict[str, Any]] = json.loads(text)
    return restated


@pytest.mark.parametrize(("name", "include_summary"), type_tests._REFUSED)
def test_another_type_gets_the_same_refusals_in_its_own_words(name, include_summary):
    kind = _price_check()
    spec, recorded = type_tests._recorded(name, include_summary)
    document = {
        **spec.model_dump(mode="json"),
        "id": "price-check-emea",
        "certified_type": kind.pin().model_dump(),
    }
    found = sdk_validation.validate(Workflow.model_validate(document), CATALOG, types=[kind])
    assert _dumped(found) == _in_its_own_words(recorded)


@pytest.mark.parametrize("include_summary", [True, False])
def test_another_type_accepts_its_own_graphs_under_any_workflow_id(include_summary):
    kind = _price_check()
    data = pricing_tests._renamed(pricing_demo.workflow(include_summary=include_summary), 4)
    data.update(id="price-check-apac", certified_type=kind.pin().model_dump())
    assert sdk_validation.validate(Workflow.model_validate(data), CATALOG, types=[kind]) == []


# A workflow that no type governs.


def _ungoverned() -> list[tuple[Workflow, dict[str, Operation]]]:
    supplier = make_bundle().content
    drafted = pricing_demo.workflow().model_dump(mode="json")
    pricing_tests._summary_into_save(drafted)
    pricing_tests._summary_into_review(drafted)
    looped = fixtures.template().model_dump(mode="json")
    looped["edges"].append(
        {"source": looped["nodes"][-1]["id"], "target": looped["nodes"][0]["id"]}
    )
    return [
        (fixtures.template(), {op.id: op for op in fixtures.operations()}),
        (fixtures.template(), {}),
        (Workflow.model_validate(looped), {op.id: op for op in fixtures.operations()}),
        (supplier.workflow, {op.id: op for op in supplier.operations}),
        (Workflow.model_validate({**drafted, "id": "another-review"}), CATALOG),
        (sample_type.workflow(), PARTS),
        (sample_type.workflow(include_summary=False, version=2), {}),
    ]


@pytest.mark.parametrize("case", range(7))
def test_a_workflow_no_type_governs_gets_exactly_the_plain_graph_check(case):
    spec, catalog = _ungoverned()[case]
    plain = sdk_validation.validate_graph(spec, catalog)
    assert sdk_validation.validate(spec, catalog) == plain
    # Neither a definition it is not pinned to nor a list of approved rules applies to it.
    assert sdk_validation.validate(spec, catalog, types=[TICKETS, PRICING]) == plain
    assert sdk_validation.validate(spec, catalog, approved_rules={}) == plain


def test_the_plain_graph_check_applies_no_type_even_to_the_pricing_review():
    spec, recorded = type_tests._recorded("no-review", True)
    plain = _codes(sdk_validation.validate_graph(spec, CATALOG))
    assert plain and not any(code.startswith("pricing_") for code in plain)
    assert any(item["code"].startswith("pricing_") for item in recorded)


# A type that cannot be resolved.


def _unresolvable() -> list[tuple[Workflow, list[CertifiedType]]]:
    stale = {**TICKETS.pin().model_dump(), "digest": "0" * 64}
    newer = TICKETS.model_copy(update={"version": 2})
    invalid = sample_type.pinned_document()
    invalid["nodes"] = [node for node in invalid["nodes"] if node["kind"] != "review"]
    invalid["edges"] = []
    rival = PRICING.model_copy(update={"id": "another-pricing-type"})
    pricing_as_tickets = {
        **pricing_demo.workflow().model_dump(mode="json"),
        "certified_type": TICKETS.pin().model_dump(),
    }
    elsewhere = {**sample_type.workflow().model_dump(mode="json"), "id": "tickets-emea"}
    return [
        (_ticket(), []),
        (_ticket(), [PRICING]),
        (_ticket(), [newer]),
        (
            Workflow.model_validate({**sample_type.pinned_document(), "certified_type": stale}),
            [TICKETS],
        ),
        (Workflow.model_validate(invalid), []),
        (pricing_demo.workflow(), [rival]),
        (Workflow.model_validate(pricing_as_tickets), [TICKETS]),
        (
            Workflow.model_validate({**elsewhere, "certified_type": PRICING.pin().model_dump()}),
            [TICKETS],
        ),
    ]


@pytest.mark.parametrize("case", range(8))
def test_a_type_that_cannot_be_resolved_is_the_only_refusal(case):
    spec, known = _unresolvable()[case]
    for catalog in (PARTS, CATALOG, {}):
        for approved in (None, {}, APPROVED):
            found = sdk_validation.validate(spec, catalog, types=known, approved_rules=approved)
            assert _codes(found) == ["certified_type_unavailable"]
            assert found[0].node_id is None and found[0].field is None
            assert found[0].message.endswith(".") and spec.id not in found[0].message


# A second type, with a rule and an AI draft, checked against the definition given with it.


@pytest.mark.parametrize("include_summary", [True, False])
@pytest.mark.parametrize("version", [1, 2])
def test_a_pinned_workflow_of_a_second_type_is_accepted_under_any_workflow_id(
    include_summary, version
):
    spec = _ticket(include_summary=include_summary, version=version, workflow_id="tickets-emea")
    assert _check(spec) == []
    assert _check(spec, {**PARTS, **CATALOG}) == []
    # The same definition given twice, or alongside others, is still the one type.
    again = CertifiedType.model_validate(TICKETS.document())
    assert sdk_validation.validate(spec, PARTS, types=[TICKETS, again, _price_check()]) == []


def _without_review(document: dict[str, Any]) -> None:
    document["nodes"] = [node for node in document["nodes"] if node["kind"] != "review"]
    document["edges"] = [edge for edge in document["edges"] if "review" not in edge.values()]


def _draft_into_save(document: dict[str, Any]) -> None:
    for node in document["nodes"]:
        if node["kind"] in ("review", "publish"):
            node["bindings"]["drafted"] = {
                "source": "summary",
                "field": types.draft_output(sample_type.MODEL),
            }


def _looped(document: dict[str, Any]) -> None:
    document["edges"].append({"source": "summary", "target": "calculate"})


def _second_review(document: dict[str, Any]) -> None:
    first = next(node for node in document["nodes"] if node["kind"] == "review")
    document["nodes"].append({**first, "id": "second-review", "label": "Second opinion"})
    for edge in document["edges"]:
        if edge["source"] == first["id"]:
            edge["target"] = "second-review"
    document["edges"].append({"source": "second-review", "port": "approved", "target": "publish"})


def _stranger(document: dict[str, Any]) -> None:
    summary = next(node for node in document["nodes"] if node["id"] == "summary")
    summary.update(operation="customer.lookup.v1", label="Look someone up")
    summary["bindings"] = {"customer_id": {"source": "input", "field": "severity"}}


def test_a_second_type_s_refusals_use_its_own_prefix_and_noun():
    missing = _check(_ticket(_without_review))
    assert "type_block_missing" in _codes(missing)
    assert any("This ticket review has no Review block." in issue.message for issue in missing)

    drafted = _check(_ticket(_draft_into_save))
    assert {(i.code, i.node_id, i.field) for i in drafted} == {
        ("draft_authority", "review", "drafted"),
        ("draft_authority", "publish", "drafted"),
    }
    assert all("reads the AI summary" in issue.message for issue in drafted)

    looped = _check(_ticket(_looped))
    (cycle,) = [issue for issue in looped if issue.code == "cycle"]
    assert cycle.node_id == "summary" and "A ticket review runs each block once" in cycle.message

    doubled = _check(_ticket(_second_review))
    assert "type_block_duplicate" in _codes(doubled) and "review_count" not in _codes(doubled)
    plain = sdk_validation.validate_graph(_ticket(_second_review), PARTS)
    assert "review_count" in _codes(plain)

    identifiers = {"second-review", sample_type.MODEL.id, RULE.id, TICKETS.id}
    for issue in (*missing, *drafted, *looped, *doubled):
        assert not any(name in issue.message for name in identifiers), issue


def test_an_operation_that_is_not_approved_is_refused_in_the_type_s_words_and_only_once():
    spec = _ticket(_stranger)
    unapproved = _check(spec)
    (refused,) = [issue for issue in unapproved if issue.code == "operation_unavailable"]
    assert refused.node_id == "summary" and refused.message == (
        "'Look someone up' uses an operation that has not been approved in this workspace. "
        "Remove this block or choose an operation approved for this type."
    )
    # A type with a prefix of its own names it; one without is not called a "type operation".
    named = TICKETS.model_copy(update={"code_prefix": "ticket"})
    document = {**spec.model_dump(mode="json"), "certified_type": named.pin().model_dump()}
    renamed = sdk_validation.validate(Workflow.model_validate(document), PARTS, types=[named])
    (again,) = [issue for issue in renamed if issue.code == "operation_unavailable"]
    assert again.message == (
        "'Look someone up' uses an operation that has not been approved in this workspace. "
        "Remove this block or choose an approved ticket operation."
    )
    assert "ticket_operation_forbidden" not in _codes(renamed)
    assert "type_operation_forbidden" not in _codes(unapproved)
    lookup = next(op for op in fixtures.operations() if op.id == "customer.lookup.v1")
    approved = _check(spec, {**PARTS, lookup.id: lookup})
    assert "operation_unavailable" not in _codes(approved)
    (forbidden,) = [issue for issue in approved if issue.code == "type_operation_forbidden"]
    assert forbidden.node_id == "summary" and "Replace it with the AI summary." in forbidden.message


def test_the_operations_behind_a_governed_workflow_are_held_to_the_type_s_ai_policy():
    spec = _ticket()
    plain = sample_type.MODEL.model_copy(update={"connection": "snowflake-fixture"})
    found = _check(spec, {plain.id: plain})
    (origin,) = [issue for issue in found if issue.code == "type_part_origin"]
    assert "AI summary" in origin.message and plain.id not in origin.message
    assert _check(spec) == []
    # A workflow of the type that does not run that operation is not refused for it.
    assert _check(_ticket(include_summary=False), {plain.id: plain}) == []
    assert _check(_ticket(include_summary=False), {**CATALOG, plain.id: plain}) == []
    # An ungoverned copy of the same graph has no AI policy to be held to.
    assert sdk_validation.validate(sample_type.workflow(), {plain.id: plain}) == []


def test_the_sdk_check_holds_only_the_operations_a_pricing_review_runs_to_its_ai_policy():
    model = CATALOG["model.summary.v1"]
    plain = model.model_copy(update={"connection": "snowflake-fixture"})
    wider = {**WIDER, model.id: plain}
    # The variant with no AI summary never runs the model operation, so a catalog that
    # holds a misclassified one does not refuse it, and both checks agree.
    without = pricing_demo.workflow(include_summary=False)
    for catalog in ({**CATALOG, model.id: plain}, wider):
        assert sdk_validation.validate(without, catalog) == []
        assert server_validate(without, catalog) == []
    for seed in (1, 2, 3):
        renamed = Workflow.model_validate(pricing_tests._renamed(without, seed))
        assert sdk_validation.validate(renamed, wider) == server_validate(renamed, wider) == []
    # The variant that runs it is refused, and the server check is the SDK check.
    spec = pricing_demo.workflow()
    for catalog in ({**CATALOG, model.id: plain}, wider):
        found = sdk_validation.validate(spec, catalog)
        assert _codes(found) == ["pricing_part_origin"]
        assert "AI summary" in found[0].message and model.id not in found[0].message
        assert server_validate(spec, catalog) == found
    assert workflow_studio_sdk.validate is sdk_validation.validate


@pytest.mark.parametrize(("name", "include_summary"), type_tests._REFUSED)
def test_an_operation_no_block_runs_never_changes_what_either_check_answers(name, include_summary):
    spec, recorded = type_tests._recorded(name, include_summary)
    model = CATALOG["model.summary.v1"]
    plain = model.model_copy(update={"connection": "snowflake-fixture"})
    used = {node.operation for node in spec.nodes}
    unrelated = {op.id: op for op in fixtures.operations() if op.id not in used}
    if model.id not in used:
        unrelated[model.id] = plain  # misclassified, and not part of this workflow
    catalog = {**{key: op for key, op in CATALOG.items() if key in used}, **unrelated}
    found = _dumped(sdk_validation.validate(spec, catalog))
    assert found == _dumped(server_validate(spec, catalog))
    if not ({"operation_unavailable"} & {item["code"] for item in recorded}):
        assert found == recorded


# Rule approval.


def test_no_list_of_approved_rules_means_approval_is_not_checked_here():
    for version in (1, 2):
        assert _check(_ticket(version=version), approved_rules=None) == []


@pytest.mark.parametrize("include_summary", [True, False])
def test_a_rule_version_that_is_not_approved_is_refused_on_its_block(include_summary):
    spec = _ticket(include_summary=include_summary)
    assert _check(spec, approved_rules=APPROVED) == []
    later = sample_type.rule(2)
    cases = [
        ({}, "nothing is approved"),
        ({(RULE.id, RULE.version): "0" * 64}, "another definition was approved"),
        ({(RULE.id, 2): later.digest}, "another version was approved"),
        ({("another-rule", RULE.version): RULE.digest}, "another rule was approved"),
    ]
    for approved, why in cases:
        found = _check(spec, approved_rules=approved)
        assert _codes(found) == ["rule_unapproved"], why
        assert found[0].node_id == "calculate" and found[0].field is None
        label = next(node.label for node in spec.nodes if node.id == "calculate")
        assert f"'{label}'" in found[0].message and RULE.id not in found[0].message
        assert RULE.digest not in found[0].message
    assert _check(_ticket(version=2), approved_rules=APPROVED)[0].code == "rule_unapproved"
    both = {**APPROVED, (later.id, later.version): later.digest}
    assert _check(_ticket(version=2), approved_rules=both) == []


def test_an_unapproved_rule_is_reported_beside_the_type_s_other_refusals():
    found = _check(_ticket(_without_review), approved_rules={})
    assert {"type_block_missing", "rule_unapproved"} <= set(_codes(found))
    assert _codes(found).count("rule_unapproved") == 1


def test_the_pricing_review_has_no_rule_block_so_any_list_of_approved_rules_accepts_it():
    for approved in (None, {}, APPROVED):
        assert (
            sdk_validation.validate(pricing_demo.workflow(), CATALOG, approved_rules=approved) == []
        )
    spec, recorded = type_tests._recorded("no-review", False)
    assert _dumped(sdk_validation.validate(spec, CATALOG, approved_rules={})) == recorded


def test_the_built_in_definition_governs_a_reserved_id_whatever_else_is_given():
    spec, recorded = type_tests._recorded("swapped-exits", True)
    for known in ([], [TICKETS], [PRICING], [PRICING, TICKETS], list(types.builtin())):
        assert _dumped(sdk_validation.validate(spec, CATALOG, types=known)) == recorded
