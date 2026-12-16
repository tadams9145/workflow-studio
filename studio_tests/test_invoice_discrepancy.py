"""P04. Exercise the shipped, generic path on synthetic three-way matches."""

from dataclasses import replace

import pytest
from workflow_studio_sdk.contracts import digest
from workflow_studio_server import scope_grants, type_case_runner, type_packs
from workflow_studio_server.broker.table import effect_of
from workflow_studio_server.logic_engine import evaluate_definition

TYPE = "invoice-discrepancy"
# Independent examples. Prices are integer US cents per unit. Quantities may not exceed
# either the order or the receipt. A missing receipt takes priority over any variance.
EXAMPLES = {
    "INV-100": (1000, 10, 10, 10, "exact_match"),
    "INV-101": (1005, 10, 10, 10, "within_tolerance"),
    "INV-102": (995, 10, 10, 10, "within_tolerance"),
    "INV-103": (1006, 10, 10, 10, "price_variance"),
    "INV-104": (994, 10, 10, 10, "price_variance"),
    "INV-105": (1000, 11, 10, 11, "excess_quantity"),
    "INV-106": (1000, 10, 10, 9, "excess_quantity"),
    "INV-107": (1020, 10, 10, 0, "missing_receipt"),
    "INV-108": (1000, 10, 10, 10, "exact_match"),
    "INV-109": (1004, 10, 10, 10, "within_tolerance"),
}


def test_a_new_pack_is_discovered_and_runs_its_examples_on_the_generic_graph():
    assert TYPE in {p.descriptor.id for p in type_packs.packs()}
    pack = type_packs.get(TYPE)
    assert pack.case_runner is None and pack.descriptor.workflow_id is None
    assert [effect_of(op) for op in pack.operations] == ["read"] * 3
    assert all(op.connection == "synthetic-fixture" for op in pack.operations)
    kind = pack.descriptor
    spec = kind.templates()[0].model_copy(update={"certified_type": kind.pin()})
    results = type_case_runner.run_cases(spec, list(pack.operations), list(pack.cases), pack)
    assert len(results) == len(EXAMPLES)
    for result, case in zip(results, pack.cases, strict=True):
        finding = EXAMPLES[case.form["invoice_id"]][-1]
        accept = finding in ("exact_match", "within_tolerance")
        assert result.passed, result.failures
        assert result.observed == {
            "finding": finding,
            "route": "standard_review" if accept else "return_to_preparer",
        }
        assert result.actual_outcome == ("approved" if accept else "returned")
        completed = [step.node_id for step in result.steps if step.status == "completed"]
        assert completed == ["invoice", "order", "receipt", "match", "review"] + (
            ["save"] if accept else []
        )
    assert {case.form["invoice_id"] for case in pack.cases} == set(EXAMPLES)


def test_three_linked_reads_and_the_rule_agree_with_hand_checked_examples():
    pack = type_packs.get(TYPE)
    invoices, orders, receipts = pack.operations
    for invoice_id, (cents, units, ordered, received, finding) in EXAMPLES.items():

        def read(op, key):
            return next(case.response for case in op.fixture_cases if case.inputs == key)

        invoice = read(invoices, {"invoice_id": invoice_id})
        order = read(orders, {"po_id": invoice["po_id"]})
        receipt = read(receipts, {"po_id": invoice["po_id"]})
        assert invoice["department"] == ("LAB" if invoice_id == "INV-108" else "OPS")
        assert (invoice["invoice_unit_cents"], invoice["invoice_units"]) == (cents, units)
        assert (order["po_unit_cents"], order["ordered_units"]) == (1000, ordered)
        assert receipt["received_units"] == received
        assert receipt["receipt_present"] is (invoice_id != "INV-107")
        assert (receipt["receipt_id"] == "MISSING") is (invoice_id == "INV-107")
        rule = pack.rules[0].definition
        inputs = {**invoice, **order, **receipt}
        result = evaluate_definition(rule, {i["name"]: inputs[i["name"]] for i in rule["inputs"]})
        assert result["outputs"]["finding"] == finding
    # The rule compares the actual PO price. It cannot just recognize fixture IDs or prices.
    changed = dict(
        invoice_unit_cents=1000,
        po_unit_cents=1020,
        invoice_units=5,
        ordered_units=10,
        received_units=9,
        receipt_present=True,
    )
    assert evaluate_definition(rule, changed)["outputs"]["finding"] == "price_variance"
    changed.update(po_unit_cents=1000, received_units=0)
    assert evaluate_definition(rule, changed)["outputs"]["finding"] == "excess_quantity"


def test_scope_vocabulary_comes_from_reviewed_versions_and_keeps_unscoped_types_unscoped():
    from workflow_studio_server import finance
    from workflow_studio_server.pricing_v2 import pack as pricing

    assert scope_grants.scope_for("supplier-onboarding") is None
    assert scope_grants.scope_for("sales-movers-review") is None
    divisions = scope_grants.scope_for("pricing-review")
    assert divisions.name == "division"
    assert divisions.values == (finance.DIVISION, *pricing.DIVISIONS)
    assert type_packs.get("pricing-review", 2).policy.admission == "source"
    assert type_packs.get("pricing-review", 3).policy.admission == "source"
    departments = scope_grants.scope_for(TYPE)
    assert departments.name == "department" and departments.values == ("OPS", "LAB")


def test_conformance_binds_scope_observations_conditions_and_result_to_the_reviewed_pin():
    pack = type_packs.get(TYPE)
    from workflow_studio_server import pack_conformance

    report = pack_conformance.describe(pack)
    assert report["admission"] == "generic"
    assert report["scope"]["name"] == "department"
    assert report["record"]["key"] == "invoice_id" and report["record"]["unique"]
    assert set(report["observations"]) == {"finding", "route"}
    assert report["conditions"][0]["digest"] == pack.rules[0].digest
    fields = {field["name"]: field["type"] for field in report["result"]}
    assert fields["receipt_present"] == "boolean" and fields["received_units"] == "integer"
    assert fields["finding"] == "string" and len(fields) == 12
    assert report["pin"]["digest"] == digest(pack.descriptor.document())
    assert pack.descriptor.policy_digest
    altered = pack.descriptor.model_copy(update={"policy_digest": "a" * 64})
    assert altered.pin() != pack.descriptor.pin()
    with pytest.raises(ValueError):
        type_packs.check(replace(pack, descriptor=altered))
    with pytest.raises(ValueError):
        type_packs.check(replace(pack, policy=replace(pack.policy, scope=None)))
    with pytest.raises(ValueError):
        type_packs.check(replace(pack, policy=replace(pack.policy, record=None)))
    with pytest.raises(ValueError):
        type_packs.check(replace(pack, policy=replace(pack.policy, admission="source")))
    with pytest.raises(ValueError):
        type_packs.check(replace(pack, observed=pack.observed[:1]))
    with pytest.raises(ValueError):
        type_packs.check(
            replace(pack, descriptor=pack.descriptor.model_copy(update={"policy_digest": None}))
        )


def test_inconsistent_scope_kinds_or_records_fail_the_generic_pack_check():
    from workflow_studio_server import type_policy

    pack = type_packs.get(TYPE)

    def with_policy(**changes):
        policy = replace(pack.policy, **changes)
        pinned = policy.fingerprint(pack.operations, pack.observed)
        return replace(
            pack,
            policy=policy,
            descriptor=pack.descriptor.model_copy(update={"policy_digest": pinned}),
        )

    for invalid in (("*",), ("OPS",), ("OPS", "OPS"), (), ("lower",)):
        with pytest.raises(ValueError):
            type_packs.check(with_policy(scope=type_policy.ScopeKind("department", invalid)))
    with pytest.raises(ValueError):
        type_packs.check(with_policy(record=replace(pack.policy.record, key="department")))
    with pytest.raises(ValueError):
        type_policy.scopes(
            [pack, with_policy(scope=type_policy.ScopeKind("region", ("OPS", "LAB")))]
        )
    with pytest.raises(ValueError):
        type_policy.scopes([pack, with_policy(scope=None, record=None)])
    for mode in ("source", "finance"):
        with pytest.raises(ValueError):
            type_packs.check(with_policy(admission=mode, record=None))
    with pytest.raises(ValueError):
        type_packs.check(with_policy(scope=type_policy.ScopeKind("department", ["OPS", "LAB"])))
    with pytest.raises(ValueError):
        type_policy.scopes([pack, with_policy(record=replace(pack.policy.record, unique=False))])


def test_ci_runs_each_generic_variant_and_rejects_an_incorrect_business_expectation():
    pack = type_packs.get(TYPE)
    from workflow_studio_server import pack_conformance

    assert pack_conformance.qualify(pack)["passed"] is True
    supplier = type_packs.get("supplier-onboarding")
    assert len(pack_conformance.qualify(supplier)["variants"]) == 2
    case = pack.cases[0]
    wrong = case.model_copy(update={"expected": {**case.expected, "finding": "missing_receipt"}})
    report = pack_conformance.qualify(replace(pack, cases=(wrong, *pack.cases[1:])))
    assert not report["passed"] and report["variants"][0]["failed"] == [case.name]
    assert "INV-100" not in str(report)
    with pytest.raises(ValueError):
        pack_conformance.qualify(type_packs.get("pricing-review", 2))


def test_qualification_keeps_partial_expectations_but_refuses_cases_with_no_observation():
    from workflow_studio_server import pack_conformance

    pack = type_packs.get(TYPE)
    first = pack.cases[0]

    def with_expectations(expected):
        case = first.model_copy(update={"expected": expected})
        return replace(pack, cases=(case, *pack.cases[1:]))

    with pytest.raises(ValueError):
        pack_conformance.describe(with_expectations({}))
    partial = with_expectations({"finding": "exact_match"})
    _, suite = pack_conformance.starter_documents(partial)
    assert suite.cases[0].expected_fields == {"finding": "exact_match"}
    assert pack_conformance.qualify(partial)["passed"]
    assert not pack_conformance.qualify(with_expectations({"finding": "missing_receipt"}))["passed"]


def test_reusable_starter_round_trips_and_rehearses_without_a_customer_or_a_server(
    tmp_path, capsys
):
    import json

    from workflow_studio_sdk import WorkflowBundle, cli
    from workflow_studio_sdk.testkit import ReviewSuite
    from workflow_studio_server import pack_conformance

    from scripts import type_demo_rehearsal

    pack = type_packs.get(TYPE)
    destination = tmp_path / TYPE
    assert pack_conformance.main([TYPE, "--starter", str(destination)]) == 0
    assert "INV-100" not in capsys.readouterr().out
    bundle = WorkflowBundle.load((destination / "workflow.bundle.json").read_bytes())
    suite = ReviewSuite.load((destination / "review-cases.json").read_bytes(), bundle)
    assert bundle.content.workflow.certified_type == pack.descriptor.pin()
    assert type_demo_rehearsal.shape_problems(pack, [TYPE]) == []
    assert cli.main(["test", str(destination / "workflow.bundle.json")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] and report["review_case_count"] == len(EXAMPLES)
    assert type_demo_rehearsal.starter_problems(report, suite.model_dump()) == []


def test_return_checks_the_declared_packet_even_when_nothing_is_saved():
    from workflow_studio_sdk.testkit import ReviewSuite
    from workflow_studio_server import developer_tools, pack_conformance

    pack = type_packs.get(TYPE)
    case = next(case for case in pack.cases if case.name == "missing-receipt")
    for finding, passes in (("missing_receipt", True), ("price_variance", False)):
        partial = case.model_copy(update={"expected": {"finding": finding}})
        cases = (*pack.cases[:2], partial)
        bundle, suite = pack_conformance.starter_documents(replace(pack, cases=cases))
        loaded = ReviewSuite.load(suite.model_dump_json(), bundle)
        returned = next(item for item in loaded.cases if item.name == case.name)
        assert returned.expected_fields == {}
        assert returned.expected_packet_fields == {"finding": finding}
        report = developer_tools.run_rehearsal(bundle, loaded)
        observed = next(row for row in report["review_cases"] if row["name"] == case.name)
        assert observed["status"] == "rejected"
        assert observed["finding"] == "missing_receipt"
        assert observed["passed"] is report["passed"] is passes


def test_packet_expectations_stay_optional_and_separate_from_returned_results():
    from workflow_studio_sdk.testkit import ReviewCase

    old = {"name": "returned", "inputs": {}, "exercise": "reject", "expected_fields": {}}
    assert ReviewCase.model_validate(old).model_dump() == old
    packet = {**old, "expected_packet_fields": {"finding": "missing_receipt"}}
    with pytest.raises(ValueError, match="cannot declare a result"):
        ReviewCase.model_validate({**packet, "expected_fields": {"finding": "missing_receipt"}})
    with pytest.raises(ValueError, match="before review"):
        ReviewCase.model_validate({**packet, "exercise": "unavailable_operation"})
    with pytest.raises(ValueError, match="too large"):
        ReviewCase.model_validate({**old, "expected_packet_fields": {"detail": "x" * 16000}})
