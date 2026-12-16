"""Import and offline-proposal outcomes are tested against independent expected values."""

import hashlib
import json
from copy import deepcopy

import pytest
from workflow_studio_server.logic_assistance import import_candidate
from workflow_studio_server.logic_engine import evaluate_definition
from workflow_studio_server.logic_engine import test_definition as check_examples


def base():
    return {
        "id": "routing-scale",
        "label": "Routing scale",
        "description": "",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [{"name": "age", "type": "integer"}],
        "output_fields": [{"name": "remaining", "type": "integer"}],
        "constraints": {},
        "table": None,
        "derived": [
            {
                "id": "derived",
                "name": "remaining",
                "expr": {"id": "target", "op": "literal", "type": "integer", "value": 60},
            }
        ],
        "outputs": {"remaining": {"id": "result", "op": "ref", "name": "remaining"}},
        "cases": [
            {
                "id": "zero",
                "inputs": {"age": 0},
                "expect": {"kind": "output", "outputs": {"remaining": 60}},
            },
            {
                "id": "five",
                "inputs": {"age": 5},
                "expect": {"kind": "output", "outputs": {"remaining": 55}},
            },
        ],
    }


def test_formula_preview_preserves_authored_cases_and_hash():
    draft = base()
    original = deepcopy(draft)
    source = "=60-A2"
    report = import_candidate(
        draft, "spreadsheet_formula", source, {"cells": {"A2": "age"}, "target": "remaining"}
    )
    assert report["status"] == "ready", report
    assert report["source_digest"] == hashlib.sha256(source.encode()).hexdigest()
    candidate = report["proposal"]
    assert draft == original and candidate["cases"] == original["cases"]
    assert check_examples(candidate)["passed"]
    assert evaluate_definition(candidate, {"age": 42})["outputs"] == {"remaining": 18}


@pytest.mark.parametrize(
    "source",
    [
        "=SUM(A2:A9)",
        "=[Elsewhere.xlsx]A1",
        "=NOW()",
        "=SomeName",
        "=CALL(A1)",
        "Sub Initialise()",
        "=A1/A2",
    ],
)
def test_unsupported_features_return_no_program(source):
    report = import_candidate(
        base(),
        "spreadsheet_formula",
        source,
        {"cells": {"A1": "age", "A2": "age"}, "target": "remaining"},
    )
    assert report["status"] == "unsupported" and report["proposal"] is None


def test_missing_mapping_is_reported_separately():
    report = import_candidate(
        base(), "spreadsheet_formula", "=60-A2", {"cells": {}, "target": "remaining"}
    )
    assert report["status"] == "needs_mapping" and report["proposal"] is None


def test_csv_and_json_preview_typed_rows_and_conflicting_keys():
    d = base()
    d["output_fields"] = [{"name": "queue", "type": "string"}]
    d["outputs"] = {}
    d["table"] = {
        "rows": [],
        "otherwise": {
            "queue": {"id": "other", "op": "literal", "type": "string", "value": "other"}
        },
    }
    d["cases"] = [
        {
            "id": "young",
            "inputs": {"age": 5},
            "expect": {"kind": "output", "outputs": {"queue": "junior"}},
        },
        {
            "id": "older",
            "inputs": {"age": 8},
            "expect": {"kind": "output", "outputs": {"queue": "other"}},
        },
    ]
    m = {"conditions": {"Age": "age"}, "outputs": {"Queue": "queue"}}
    for fmt, source in [
        ("csv_table", "id,Age,Queue\njunior,5,junior\n"),
        ("json_table", json.dumps([{"id": "junior", "Age": 5, "Queue": "junior"}])),
    ]:
        r = import_candidate(d, fmt, source, m)
        assert r["status"] == "ready", r
        assert check_examples(r["proposal"])["passed"]
        assert evaluate_definition(r["proposal"], {"age": 7})["outputs"] == {"queue": "other"}
    overlap = import_candidate(d, "csv_table", "id,Age,Queue\na,5,a\nb,5,b\n", m)
    assert overlap["status"] == "conflict" and overlap["proposal"] is None
    assert (
        import_candidate(d, "json_table", '[{"id":"a","Age":5,"Age":7,"Queue":"x"}]', m)["proposal"]
        is None
    )


@pytest.mark.parametrize("source", ["=IF(A1=B1,1,0)", "=IF(IF(TRUE,A1,B1)>B1,1,0)"])
def test_text_comparisons_do_not_silently_change_spreadsheet_collation(source):
    d = base()
    d["inputs"] += [{"name": "upper", "type": "string"}, {"name": "lower", "type": "string"}]
    d["cases"] = [
        {
            "id": "mixed-case",
            "inputs": {"age": 1, "upper": "Y", "lower": "y"},
            "expect": {"kind": "output", "outputs": {"remaining": 1}},
        }
    ]
    r = import_candidate(
        d,
        "spreadsheet_formula",
        source,
        {"cells": {"A1": "upper", "B1": "lower"}, "target": "remaining"},
    )
    assert r["status"] == "unsupported" and r["proposal"] is None
    assert "numeric" in r["diagnostics"][0]["message"]
