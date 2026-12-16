from copy import deepcopy

from workflow_studio_sdk.contracts import encoded
from workflow_studio_server.logic_engine import (
    evaluate_definition,
    parse_expression,
    validate_definition,
)

DECIMAL = {"type": "string", "format": "decimal"}
INTEGER = {"type": "integer"}
STRING = {"type": "string"}


def field(name, schema):
    return {"name": name, **schema}


def record(*properties):
    return {"type": "object", "properties": list(properties)}


def array(items):
    return {"type": "array", "items": items}


def program(inputs, outputs):
    return {
        "id": "collection-logic",
        "label": "Collection logic",
        "description": "",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [field(name, schema) for name, schema in inputs.items()],
        "output_fields": [field(name, schema) for name, (schema, _) in outputs.items()],
        "constraints": {},
        "derived": [],
        "table": None,
        "outputs": {
            name: parse_expression(formula, id_prefix=name)
            for name, (_, formula) in outputs.items()
        },
        "cases": [],
    }


def test_procurement_filters_rounds_lines_and_keeps_currencies_distinct():
    line = record(field("line_id", STRING), field("currency", STRING), field("amount", DECIMAL))
    total = record(field("currency", STRING), field("amount", DECIMAL))
    rule = program(
        {"lines": array(line)},
        {
            "included_lines": (array(line), "rounded_lines"),
            "totals": (array(total), 'group_sum(rounded_lines,"currency","amount")'),
        },
    )
    rule["derived"] = [
        {
            "id": "positive-line-values",
            "name": "rounded_lines",
            "expr": parse_expression(
                'map(filter(lines,field(item,"amount") > 0.0,"item"),'
                'set_field(line,round(field(line,"amount"),2,"half_even"),"amount"),"line")',
                id_prefix="rounded",
            ),
        }
    ]
    inputs = {
        "lines": [
            {"line_id": "l1", "currency": "GBP", "amount": "1.005"},
            {"line_id": "l2", "currency": "USD", "amount": "2.355"},
            {"line_id": "l3", "currency": "GBP", "amount": "1.005"},
            {"line_id": "ignored", "currency": "EUR", "amount": "0.0"},
        ]
    }
    result = evaluate_definition(rule, inputs)
    assert result["kind"] == "output", result
    assert result["outputs"] == {
        "included_lines": [
            {"line_id": "l1", "currency": "GBP", "amount": "1.00"},
            {"line_id": "l2", "currency": "USD", "amount": "2.36"},
            {"line_id": "l3", "currency": "GBP", "amount": "1.00"},
        ],
        "totals": [
            {"currency": "GBP", "amount": "2.0"},
            {"currency": "USD", "amount": "2.36"},
        ],
    }
    assert evaluate_definition(rule, {"lines": []})["outputs"] == {
        "included_lines": [],
        "totals": [],
    }
    assert inputs["lines"][0]["amount"] == "1.005"


def test_document_completeness_uses_pinned_lookup_and_declared_source_order():
    attachment = record(field("document_id", STRING), field("original_name", STRING))
    rule = program(
        {"packet": STRING, "attachments": array(attachment)},
        {
            "missing": (
                array(STRING),
                'missing_ids(field(lookup(packet,"requirements"),"required"),attachments,"document_id")',
            )
        },
    )
    rule["references"] = {
        "requirements": {
            "version": 2,
            "fields": [field("packet_type", STRING), field("required", array(STRING))],
            "key": "packet_type",
            "rows": [
                {"packet_type": "basic", "required": ["instructions"]},
                {
                    "packet_type": "inspection",
                    "required": ["photo", "signoff", "map", "instructions"],
                },
            ],
        }
    }
    result = evaluate_definition(
        rule,
        {
            "packet": "inspection",
            "attachments": [
                {"document_id": "map", "original_name": "test-map.png"},
                {"document_id": "unrelated", "original_name": "test-other.png"},
                {"document_id": "map", "original_name": "duplicate-map.png"},
            ],
        },
    )
    assert result["kind"] == "output", result
    assert result["outputs"] == {"missing": ["photo", "signoff", "instructions"]}
    failure = evaluate_definition(rule, {"packet": "unknown", "attachments": []})
    assert failure["code"] == "missing_lookup"
    assert failure["clause_id"] == "missing.3"
    assert "unknown" not in encoded(failure)


def test_lookup_numeric_duplicate_keys_are_rejected_before_evaluation():
    rule = program({"key": DECIMAL}, {"label": (STRING, 'field(lookup(key,"table"),"label")')})
    rule["references"] = {
        "table": {
            "version": 1,
            "fields": [field("amount", DECIMAL), field("label", STRING)],
            "key": "amount",
            "rows": [{"amount": "1.00", "label": "one"}, {"amount": "1.0", "label": "duplicate"}],
        }
    }
    assert validate_definition(rule)[0]["code"] == "duplicate_lookup_key"
    rule["references"]["table"]["rows"][1]["amount"] = "1.00"
    assert validate_definition(rule)[0]["code"] == "duplicate_lookup_key"


def test_typed_empty_sum_and_collection_bound():
    rule = program(
        {"decimals": array(DECIMAL), "integers": array(INTEGER)},
        {"dec_total": (DECIMAL, "sum(decimals)"), "int_total": (INTEGER, "sum(integers)")},
    )
    empty = evaluate_definition(rule, {"decimals": [], "integers": []})
    assert empty["outputs"] == {"dec_total": "0.0", "int_total": 0}
    max_items = evaluate_definition(rule, {"decimals": ["1.00"] * 50, "integers": [2] * 50})
    assert max_items["outputs"] == {"dec_total": "50.0", "int_total": 100}
    excess = evaluate_definition(rule, {"decimals": [], "integers": [2] * 51})
    assert excess["code"] == "invalid_input"
    assert excess["field"] == "integers"


def test_operation_budget_and_explanation_truncation_are_independent():
    rule = program(
        {"numbers": array(INTEGER)},
        {"values": (array(INTEGER), 'map(numbers,(((n + 1) + 1) + 1) + 1,"n")')},
    )
    result = evaluate_definition(rule, {"numbers": [5] * 50})
    assert result["outputs"]["values"] == [9] * 50
    assert result["explanation"]["truncated"]
    assert len(result["explanation"]["entries"]) == 200

    rule["derived"] = [
        {
            "id": "big-map",
            "name": "large",
            "expr": parse_expression(
                'map(numbers,map(numbers,map(numbers,c,"c"),"b"),"a")',
                id_prefix="large",
            ),
        }
    ]
    failure = evaluate_definition(rule, {"numbers": [5] * 50})
    assert failure["code"] == "budget_exceeded"
    assert failure["budget"] == {"operations": 10_000}
    assert "outputs" not in failure


def test_wire_budget_bounds_repeated_structures_without_changing_success():
    rule = program(
        {"values": array(STRING)},
        {"value": (INTEGER, "1")},
    )
    for i in range(8):
        prior = "values" if i == 0 else f"group_{i - 1}"
        rule["derived"].append(
            {
                "id": f"group-{i}",
                "name": f"group_{i}",
                "expr": parse_expression(f'map(values,{prior},"item")', id_prefix=f"group-{i}"),
            }
        )
    output = evaluate_definition(rule, {"values": ["x"] * 50})
    assert output["outputs"] == {"value": 1}
    assert output["explanation"]["truncated"]
    assert len(encoded(output["explanation"]).encode()) <= 64 * 1024

    exported = deepcopy(rule)
    exported["output_fields"] = [field("value", array(array(STRING)))]
    exported["outputs"]["value"] = parse_expression("group_0", id_prefix="out")
    oversize = evaluate_definition(exported, {"values": ["x" * 17] * 50})
    assert oversize["code"] == "budget_exceeded"
    assert oversize["field"] == "value"
