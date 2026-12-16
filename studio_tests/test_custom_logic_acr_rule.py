"""Qualify the fictional single-machine rule through the generic logic API."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from test_custom_logic_runtime import checked, identity, publish_rule, save_rule
from workflow_studio_server import finance_domain
from workflow_studio_server.api import create_app
from workflow_studio_server.logic_engine import evaluate_definition
from workflow_studio_server.runtime import Studio

from examples.custom_logic.acr_rule import AMOUNTS, line_inputs, rule_definition


def dossier_with(status, amounts):
    dossier = finance_domain.example_dossier()
    line = dossier["changes"][0]
    line.update(zip(AMOUNTS, amounts, strict=True))
    dossier["opa_status"] = status
    header = "|".join(
        (
            "ACR",
            dossier["acr_id"],
            str(dossier["revision"]),
            dossier["agreement_id"],
            dossier["division"],
            dossier["source_as_of"],
            dossier["effective_on"],
            status,
        )
    )
    values = "|".join(
        ("CHANGE", line["id"], line["kind"], *amounts, line["currency"], line["unit"])
    )
    dossier["documents"][0]["text"] = f"{header}\n{values}"
    return dossier, line


@pytest.mark.parametrize(
    ("status", "amounts", "expected"),
    [
        (
            "none",
            ("20.000", "16.015", "16.02", "16.015"),
            {
                "outcome": "below_reference",
                "delta": "-3.98",
                "meets_pc1": False,
                "meets_preferred": True,
            },
        ),
        (
            "none",
            ("25.005", "25.000", "25.00", "24.50"),
            {"outcome": "passes", "delta": "0.00", "meets_pc1": True, "meets_preferred": True},
        ),
        (
            "in_flight",
            ("-999999999999999999.0", "999999999999999999.0", "0.00", "0.00"),
            {"outcome": "opa_in_flight", "delta": None, "meets_pc1": None, "meets_preferred": None},
        ),
    ],
)
def test_unseen_rules_match_documented_finance_arithmetic(status, amounts, expected):
    dossier, line = dossier_with(status, amounts)
    actual = evaluate_definition(rule_definition(), line_inputs(dossier, line))
    assert actual["kind"] == "output"
    assert actual["outputs"] == expected
    (finding,) = finance_domain.evaluate(dossier)["findings"]
    assert finding["outcome"] == expected["outcome"]
    comparison = finding["comparison"]
    if status == "in_flight":
        assert comparison is None
    else:
        assert {key: comparison[key] for key in expected.keys() - {"outcome"}} == {
            key: expected[key] for key in expected.keys() - {"outcome"}
        }


def test_projection_enforces_scope_and_preserves_raw_facts_for_typed_validation():
    dossier = finance_domain.example_dossier()
    line = dossier["changes"][0]
    with pytest.raises(ValueError, match="policy or division"):
        line_inputs({**dossier, "division": "OTHER"}, line)
    with pytest.raises(ValueError, match="policy or division"):
        line_inputs({**dossier, "policy_id": "other"}, line)
    with pytest.raises(ValueError, match="exactly the cited dossier line"):
        line_inputs(dossier, {**line, "requested": "0.00"})
    with pytest.raises(ValueError, match="exactly the cited dossier line"):
        line_inputs({**dossier, "changes": [line, {**line, "id": "SECOND"}]}, line)
    unsupported = {**line, "kind": "simple_add"}
    with pytest.raises(ValueError, match="machine_price"):
        line_inputs({**dossier, "changes": [unsupported]}, unsupported)

    for field, value in [
        ("currency", "EUR"),
        ("unit", "box"),
        ("current", None),
        ("requested", 120.0),
        ("pc1", "1e2"),
        ("preferred", "120.0000001"),
    ]:
        invalid = {**line, field: value}
        inputs = line_inputs({**dossier, "changes": [invalid]}, invalid)
        assert inputs[field] == value
        result = evaluate_definition(rule_definition(), inputs)
        assert (result["kind"], result["code"], result["field"]) == (
            "input_error",
            "invalid_input",
            field,
        )
    absent = {key: value for key, value in line.items() if key != "pc1"}
    inputs = line_inputs({**dossier, "changes": [absent]}, absent)
    assert "pc1" not in inputs
    rejected = evaluate_definition(rule_definition(), inputs)
    assert (rejected["code"], rejected["field"]) == ("missing_required", "pc1")
    invalid_opa = line_inputs({**dossier, "opa_status": "unknown"}, line)
    assert invalid_opa["opa_status"] == "unknown"
    assert evaluate_definition(rule_definition(), invalid_opa)["field"] == "opa_status"


def test_publication_requires_both_outcomes_and_pins_the_exact_rule(tmp_path):
    studio = Studio(tmp_path / "acr-synthetic-qualification.sqlite")
    try:
        app = create_app(studio)
        with TestClient(app) as author:
            identity(app, author)
            rule = rule_definition()
            incomplete = deepcopy(rule)
            incomplete["cases"] = [
                case for case in incomplete["cases"] if case["id"] != "in-flight"
            ]
            saved = checked(save_rule(author, incomplete, workflow=None))
            disallowed = checked(publish_rule(author, saved), status=422)
            assert disallowed["code"] == "case_coverage"

            complete = checked(save_rule(author, rule, revision=saved["revision"], workflow=None))
            qualifier = {"revision": complete["revision"], "digest": complete["digest"]}
            dossier, line = dossier_with("none", ("25.00", "24.975", "24.97", "24.975"))
            unseen = {
                "id": "unseen-negative-tie",
                "inputs": line_inputs(dossier, line),
                "expect": {
                    "kind": "output",
                    "outputs": {
                        "outcome": "passes",
                        "delta": "-0.02",
                        "meets_pc1": True,
                        "meets_preferred": True,
                    },
                },
            }
            path = f"/api/logic/definitions/{rule['id']}"
            report = checked(
                author.post(
                    f"{path}/test",
                    json={**qualifier, "cases": [*rule["cases"], unseen]},
                )
            )
            assert report["passed"]
            assert report["analysis"]["status"] == "proven"
            assert report["coverage"] == {"rows": ["in-flight-machine-price"], "otherwise": True}
            frozen = checked(publish_rule(author, complete))
            assert frozen == {
                "id": rule["id"],
                "version": 1,
                "digest": complete["digest"],
                "definition": rule,
            }
            assert checked(author.get(f"{path}/versions/1")) == frozen
    finally:
        studio.close()
