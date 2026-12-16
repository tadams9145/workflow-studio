"""Known-answer tests for the fictional ACR business evaluator."""

from decimal import Context, localcontext
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from workflow_studio_sdk import Workflow, WorkflowBundle, validate
from workflow_studio_sdk.contracts import check_payload, digest
from workflow_studio_server.finance_domain import (
    EVALUATOR_DIGEST,
    POLICY_DIGEST,
    FinanceDomainError,
    check_in_flight_opa,
    demo_policy,
    evaluate,
    example_dossier,
    input_fields,
    operation_digests,
    result_fields,
    validate_freshness,
    workflow_execution_digest,
)

from examples.finance_review.business import make_bundle

_SOURCE_TIME = "2026-11-16T12:00:00Z"
_BASE_DOCUMENT = (
    "ACR|ACR-5812|7|AGR-8173|DEMO|2026-11-16T12:00:00Z|2026-11-17|none\n"
    "CHANGE|L-1|machine_price|100.00|120.00|110.00|115.00|USD|each"
)


def _base() -> dict[str, Any]:
    return {
        "acr_id": "ACR-5812",
        "revision": 7,
        "agreement_id": "AGR-8173",
        "division": "DEMO",
        "source_as_of": _SOURCE_TIME,
        "effective_on": "2026-11-17",
        "opa_status": "none",
        "policy_id": "demo-machine-v1",
        "documents": [{"id": "D-1", "text": _BASE_DOCUMENT}],
        "changes": [
            {
                "id": "L-1",
                "kind": "machine_price",
                "current": "100.00",
                "requested": "120.00",
                "pc1": "110.00",
                "preferred": "115.00",
                "currency": "USD",
                "unit": "each",
                "document_id": "D-1",
            }
        ],
        "coverage_complete": True,
    }


def test_independent_route_oracle_and_source_location() -> None:
    dossier = _base()
    check_payload(input_fields(), {"generation": 42, "dossier": dossier})
    outcome = evaluate(dossier)
    check_payload(result_fields(), outcome)
    assert {key: outcome[key] for key in ("acr_id", "agreement_id", "revision", "policy_id")} == {
        "acr_id": "ACR-5812",
        "agreement_id": "AGR-8173",
        "revision": 7,
        "policy_id": "demo-machine-v1",
    }
    assert outcome["context"] == {
        "division": "DEMO",
        "effective_on": "2026-11-17",
        "opa_status": "none",
    }
    assert outcome["source_as_of"] == _SOURCE_TIME
    assert outcome["policy_digest"] == POLICY_DIGEST == digest(demo_policy())
    assert outcome["synthetic"] is True
    assert outcome["recommendation"] == "continue"
    assert outcome["route"] == {
        "action": "route",
        "change_type": "machine_price",
        "approval_level": "DEMO-ZCAF-1",
        "recipient_role": "Demo COE approver",
        "corrections": [],
    }
    assert outcome["findings"] == [
        {
            "id": "L-1",
            "kind": "machine_price",
            "outcome": "passes",
            "rule_id": "demo-price-reference-v1",
            "citation": {
                "document_id": "D-1",
                "document_digest": sha256(_BASE_DOCUMENT.encode()).hexdigest(),
                "line": 2,
            },
            "comparison": {
                "current": "100.00",
                "requested": "120.00",
                "pc1": "110.00",
                "preferred": "115.00",
                "currency": "USD",
                "unit": "each",
                "delta": "20.00",
                "meets_pc1": True,
                "meets_preferred": True,
            },
        }
    ]
    assert evaluate(dossier) == outcome


def test_source_mutation_on_same_case_and_revision_changes_result() -> None:
    dossier = _base()
    dossier["changes"][0]["requested"] = "105.00"
    with pytest.raises(FinanceDomainError, match="^conflicting_source$"):
        evaluate(dossier)
    dossier["documents"][0]["text"] = _BASE_DOCUMENT.replace("|120.00|", "|105.00|")
    outcome = evaluate(dossier)
    assert outcome["recommendation"] == "return"
    assert outcome["findings"][0]["outcome"] == "below_reference"
    comparison = outcome["findings"][0]["comparison"]
    assert (comparison["delta"], comparison["meets_pc1"], comparison["meets_preferred"]) == (
        "5.00",
        False,
        False,
    )
    assert outcome["route"]["action"] == "return"
    assert outcome["route"]["approval_level"] is None
    assert outcome["route"]["recipient_role"] == "Demo sales admin"
    assert "L-1" in outcome["route"]["corrections"][0]


def test_opa_machine_hold_skips_price_comparison() -> None:
    dossier = _base()
    dossier["opa_status"] = "in_flight"
    dossier["documents"][0]["text"] = _BASE_DOCUMENT.replace("|none\n", "|in_flight\n")
    assert check_in_flight_opa(dossier) == {"opa_status": "in_flight", "held_change_ids": ["L-1"]}
    outcome = evaluate(dossier)
    finding = outcome["findings"][0]
    assert outcome["recommendation"] == "return"
    assert (finding["outcome"], finding["rule_id"], finding["comparison"]) == (
        "opa_in_flight",
        "demo-opa-hold-v1",
        None,
    )
    assert "OPA" in outcome["route"]["corrections"][0]


def test_freshness_boundary_uses_source_time() -> None:
    dossier = _base()
    validate_freshness(dossier, "2026-11-16T12:30:00+00:00")
    with pytest.raises(FinanceDomainError, match="^stale_source$"):
        validate_freshness(dossier, "2026-11-16T12:30:00.000001+00:00")
    with pytest.raises(FinanceDomainError, match="^future_source$"):
        validate_freshness(dossier, "2026-11-16T11:59:59.999999Z")
    dossier["coverage_complete"] = False
    with pytest.raises(FinanceDomainError, match="^incomplete_source$"):
        validate_freshness(dossier, _SOURCE_TIME)


def test_sample_matches_contract_with_injected_clock() -> None:
    now_iso = "2026-11-16T13:59:59.000001+00:00"
    dossier = example_dossier(now_iso)
    assert dossier["source_as_of"] == now_iso
    validate_freshness(dossier, now_iso)
    assert evaluate(dossier)["recommendation"] == "continue"


def _replace_price(dossier: dict[str, Any], field: str, old: str, new: str | None) -> None:
    dossier["changes"][0][field] = new
    token = new if new is not None else "MISSING"
    dossier["documents"][0]["text"] = dossier["documents"][0]["text"].replace(
        f"|{old}|", f"|{token}|"
    )


@pytest.mark.parametrize(
    ("requested", "outcome", "delta", "checks"),
    [
        ("115.00", "passes", "15.00", (True, True)),
        ("114.999999", "below_reference", "15.00", (True, False)),
        ("120.005", "passes", "20.00", (True, True)),
        ("120.015", "passes", "20.02", (True, True)),
        ("99.975", "below_reference", "-0.02", (False, False)),
        ("99.999999", "below_reference", "0.00", (False, False)),
    ],
)
def test_exact_comparisons_use_unrounded_values_and_half_even_delta(
    requested: str, outcome: str, delta: str, checks: tuple[bool, bool]
) -> None:
    dossier = _base()
    _replace_price(dossier, "requested", "120.00", requested)
    with localcontext(Context(prec=2)):
        record = evaluate(dossier)["findings"][0]
    assert record["outcome"] == outcome
    comparison = record["comparison"]
    assert comparison["requested"] == requested
    assert comparison["delta"] == delta
    assert (comparison["meets_pc1"], comparison["meets_preferred"]) == checks


def test_explicit_zero_and_missing_have_different_outcomes() -> None:
    dossier = _base()
    _replace_price(dossier, "current", "100.00", "0.00")
    _replace_price(dossier, "pc1", "110.00", "0.00")
    outcome = evaluate(dossier)
    assert outcome["findings"][0]["comparison"]["delta"] == "120.00"
    assert outcome["findings"][0]["comparison"]["meets_pc1"] is True
    _replace_price(dossier, "preferred", "115.00", None)
    with pytest.raises(FinanceDomainError, match="^missing_facts$"):
        evaluate(dossier)


def test_simple_add_under_in_flight_opa_still_compares_prices() -> None:
    dossier = _base()
    dossier["opa_status"] = "in_flight"
    dossier["changes"][0]["kind"] = "simple_add"
    dossier["documents"][0]["text"] = _BASE_DOCUMENT.replace("|none\n", "|in_flight\n").replace(
        "|machine_price|", "|simple_add|"
    )
    assert check_in_flight_opa(dossier)["held_change_ids"] == []
    outcome = evaluate(dossier)
    assert outcome["recommendation"] == "continue"
    assert outcome["route"]["change_type"] == "simple_add"
    assert outcome["findings"][0]["comparison"]["delta"] == "20.00"


@pytest.mark.parametrize("opa_status", ["none", "in_flight"])
def test_mixed_lines_keep_all_findings_and_return_if_any_line_fails(opa_status: str) -> None:
    dossier = _base()
    dossier["opa_status"] = opa_status
    dossier["changes"].insert(
        0,
        {
            "id": "L-2",
            "kind": "simple_add",
            "current": "100.00",
            "requested": "105.00" if opa_status == "none" else "120.00",
            "pc1": "110.00",
            "preferred": "115.00",
            "currency": "USD",
            "unit": "each",
            "document_id": "D-1",
        },
    )
    add_line = (
        "CHANGE|L-2|simple_add|100.00|105.00|110.00|115.00|USD|each"
        if opa_status == "none"
        else "CHANGE|L-2|simple_add|100.00|120.00|110.00|115.00|USD|each"
    )
    dossier["documents"][0]["text"] = (
        _BASE_DOCUMENT.replace("|none\n", f"|{opa_status}\n") + "\n" + add_line + "\n"
    )
    outcome = evaluate(dossier)
    assert outcome["recommendation"] == "return"
    assert outcome["route"]["change_type"] == "mixed"
    assert len(outcome["route"]["corrections"]) == 1
    assert [(f["id"], f["citation"]["line"], f["outcome"]) for f in outcome["findings"]] == (
        [("L-2", 3, "below_reference"), ("L-1", 2, "passes")]
        if opa_status == "none"
        else [("L-2", 3, "passes"), ("L-1", 2, "opa_in_flight")]
    )


@pytest.mark.parametrize(
    ("field", "original", "unsupported", "code"),
    [
        ("kind", "machine_price", "contract_terms", "unsupported_change"),
        ("currency", "USD", "CAD", "unsupported_currency"),
        ("unit", "each", "hour", "unsupported_unit"),
        ("currency", "USD", "", "missing_facts"),
    ],
)
def test_other_documented_change_facts_fail_with_bounded_codes(
    field: str, original: str, unsupported: str, code: str
) -> None:
    dossier = _base()
    dossier["changes"][0][field] = unsupported
    dossier["documents"][0]["text"] = _BASE_DOCUMENT.replace(f"|{original}", f"|{unsupported}")
    with pytest.raises(FinanceDomainError, match=f"^{code}$") as raised:
        evaluate(dossier)
    assert raised.value.code == code


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("opa_status", "unknown", "unsupported_opa"),
        ("policy_id", "caller-selected", "unsupported_policy"),
        ("division", "OTHER", "unsupported_policy"),
        ("source_as_of", "2026-11-16T12:00:00-01:00", "invalid_source_time"),
        ("agreement_id", "", "missing_facts"),
        ("revision", True, "invalid_dossier"),
        ("revision", 0, "invalid_dossier"),
        ("coverage_complete", False, "incomplete_source"),
        ("changes", [], "missing_facts"),
        ("documents", [], "missing_facts"),
    ],
)
def test_other_snapshot_facts_fail_with_bounded_codes(field: str, value: Any, code: str) -> None:
    dossier = _base()
    dossier[field] = value
    with pytest.raises(FinanceDomainError, match=f"^{code}$"):
        evaluate(dossier)


@pytest.mark.parametrize(
    ("document", "code"),
    [
        ("Uploaded proposal text", "unsupported_document"),
        (_BASE_DOCUMENT.replace("\n", "\r\n"), "unsupported_document"),
        (_BASE_DOCUMENT + "\n" + _BASE_DOCUMENT.split("\n")[1], "conflicting_source"),
        (_BASE_DOCUMENT.replace("|L-1|", "|L-2|"), "conflicting_source"),
        (_BASE_DOCUMENT.replace("|none\n", "|in_flight\n"), "conflicting_source"),
        (_BASE_DOCUMENT.replace("|AGR-8173|", "|AGR-9999|"), "conflicting_source"),
        (_BASE_DOCUMENT.replace("|120.00|", "|120.000|"), "conflicting_source"),
    ],
)
def test_document_grammar_rejects_unsupported_or_conflicting_evidence(
    document: str, code: str
) -> None:
    dossier = _base()
    dossier["documents"][0]["text"] = document
    with pytest.raises(FinanceDomainError, match=f"^{code}$"):
        evaluate(dossier)


def test_document_reference_must_have_exactly_one_citation() -> None:
    dossier = _base()
    dossier["changes"].append({**dossier["changes"][0], "id": "L-2"})
    with pytest.raises(FinanceDomainError, match="^missing_facts$"):
        evaluate(dossier)
    dossier["changes"][1]["id"] = "L-1"
    with pytest.raises(FinanceDomainError, match="^conflicting_source$"):
        evaluate(dossier)


def test_bounded_decimal_result_refuses_unrepresentable_delta() -> None:
    dossier = _base()
    _replace_price(dossier, "current", "100.00", "-999999999999999999.00")
    _replace_price(dossier, "requested", "120.00", "999999999999999999.00")
    with pytest.raises(FinanceDomainError, match="^unsupported_amount$"):
        evaluate(dossier)


def test_nested_contracts_reject_extra_properties_and_wrong_types() -> None:
    dossier = _base()
    result = evaluate(dossier)
    result["findings"][0]["citation"]["extra"] = True
    with pytest.raises(ValueError, match="Payload fields must match"):
        check_payload(result_fields(), result)

    dossier["changes"][0]["current"] = 100
    with pytest.raises(FinanceDomainError, match="^invalid_dossier$"):
        evaluate(dossier)
    dossier = _base()
    dossier["documents"][0]["extra"] = True
    with pytest.raises(FinanceDomainError, match="^invalid_dossier$"):
        evaluate(dossier)


def test_checked_bundle_preserves_exact_review_binding_and_artifact_pins() -> None:
    root = Path(__file__).resolve().parents[1]
    saved = root / "examples" / "finance_review" / "workflow.business.bundle.json"
    bundle = make_bundle()
    assert bundle.dumps() == saved.read_text()
    assert WorkflowBundle.load(saved.read_bytes()) == bundle
    spec = bundle.content.workflow
    operations = {op.id: op for op in bundle.content.operations}
    assert spec.id == "finance-acr-business-v1"
    assert validate(spec, operations) == []
    assert operation_digests() == {op_id: digest(op) for op_id, op in operations.items()}
    assert (
        EVALUATOR_DIGEST
        == sha256(
            (
                root
                / "packages/workflow-studio-server/src/workflow_studio_server/finance_domain.py"
            ).read_bytes()
        ).hexdigest()
    )
    assert {(edge.source, edge.port, edge.target) for edge in spec.edges} == {
        ("opa", "yes", "opa-in-flight"),
        ("opa", "no", "assess"),
        ("opa-in-flight", "next", "assess"),
        ("assess", "next", "review"),
        ("review", "approved", "publish"),
    }
    nodes = {node.id: node for node in spec.nodes}
    assert nodes["review"].bindings == nodes["publish"].bindings
    assert set(nodes["review"].bindings) == {field.name for field in result_fields()}

    edited = spec.model_dump()
    edited["name"] = "Cosmetic title"
    edited["nodes"][0]["position"] = {"x": 120, "y": 0}
    assert workflow_execution_digest(Workflow.model_validate(edited)) == workflow_execution_digest(
        spec
    )
    edited["nodes"][0]["equals"] = "none"
    assert workflow_execution_digest(Workflow.model_validate(edited)) != workflow_execution_digest(
        spec
    )
    assert [
        evaluate(case.inputs["dossier"])["recommendation"] for case in bundle.content.tests
    ] == [
        "continue",
        "return",
        "return",
        "continue",
    ]
