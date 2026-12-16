from copy import deepcopy
from decimal import ROUND_DOWN, Rounded, localcontext

import pytest
from workflow_studio_sdk.contracts import encoded
from workflow_studio_server.logic_engine import (
    analyze_table,
    evaluate_definition,
    parse_expression,
    validate_definition,
)
from workflow_studio_server.logic_engine import (
    test_definition as run_cases,
)


def definition(source="0", *, inputs=None, kind="integer"):
    output = {"name": "value", "type": kind}
    if kind in {"date", "decimal"}:
        output.update(type="string", format=kind)
    return {
        "id": "logic-test",
        "label": "Logic test",
        "description": "",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": inputs or [],
        "output_fields": [output],
        "constraints": {},
        "derived": [],
        "table": None,
        "outputs": {"value": parse_expression(source, id_prefix="out")},
        "cases": [],
    }


def row(row_id, condition, output):
    return {
        "id": row_id,
        "when": parse_expression(condition, id_prefix=f"{row_id}.when"),
        "outputs": {"value": parse_expression(output, id_prefix=f"{row_id}.out")},
    }


def table_program(rows, *, inputs=None, otherwise="-1"):
    program = definition(inputs=inputs)
    program["outputs"] = {}
    program["table"] = {
        "rows": rows,
        "otherwise": {"value": parse_expression(otherwise, id_prefix="otherwise")},
    }
    return program


@pytest.mark.parametrize(
    ("formula", "wire"),
    [
        ('round(1.005,2,"half_even")', "1.00"),
        ('round(1.005,2,"half_up")', "1.01"),
        ('round(-1.005,2,"half_up")', "-1.01"),
        ('round(-1.005,2,"half_even")', "-1.00"),
        ('div(1.004999,1.0,2,"half_up")', "1.00"),
        ('div(1.005001,1.0,2,"half_up")', "1.01"),
        ('div(2.0,3.0,2,"half_even")', "0.67"),
        ('div(0.0,-3.0,2,"half_up")', "0.00"),
        ('round(-0.1,0,"half_up")', "0.0"),
        ('round(3.5,0,"half_even")', "4.0"),
        ("1.00 + 2.0000", "3.0"),
        ("-0.000001 + 0.000001", "0.0"),
        ("1.00 * 2.0300", "2.03"),
        ('decimal("-0.00")', "-0.00"),
        ("to_decimal(500)", "500.0"),
    ],
)
def test_exact_decimal_vectors(formula, wire):
    with localcontext() as ambient:
        ambient.prec = 2
        ambient.rounding = ROUND_DOWN
        ambient.traps[Rounded] = True
        result = evaluate_definition(definition(formula, kind="decimal"), {})
    assert result["kind"] == "output", result
    assert result["outputs"] == {"value": wire}


@pytest.mark.parametrize(
    ("formula", "kind", "error"),
    [
        ("9007199254740991 + 1", "integer", "numeric_overflow"),
        ("to_integer(1.20)", "integer", "type_mismatch"),
        ("0.000001 * 0.000001", "decimal", "numeric_overflow"),
        (
            "mul(mul(999999999999999999.0,999999999999999999.0),"
            "mul(999999999999999999.0,999999999999999999.0))",
            "decimal",
            "numeric_overflow",
        ),
        ('div(1.00,0.00,2,"half_even")', "decimal", "divide_by_zero"),
    ],
)
def test_arithmetic_failures_report_responsible_clause(formula, kind, error):
    result = evaluate_definition(definition(formula, kind=kind), {})
    assert (result["kind"], result["code"], result["clause_id"], result["field"]) == (
        "evaluation_error",
        error,
        "out.1",
        "value",
    )
    assert "outputs" not in result


def test_decimal_equality_and_output_wire_matching_are_distinct():
    logic = definition("if(1.0 == 1.00, 1.00, 0.0)", kind="decimal")
    logic["cases"] = [
        {"id": "wire", "inputs": {}, "expect": {"kind": "output", "outputs": {"value": "1.0"}}}
    ]
    result = run_cases(logic)
    assert not result["passed"]
    assert result["cases"][0]["actual"]["outputs"] == {"value": "1.00"}


def test_nullable_and_missing_values_require_distinct_guards():
    inputs = [{"name": "note", "type": "string", "nullable": True, "required": False}]
    assert (
        validate_definition(definition("length(note)", inputs=inputs))[0]["code"] == "type_mismatch"
    )
    assert validate_definition(definition("if(is_null(note),0,length(note))", inputs=inputs))
    logic = definition("if(missing(note), -2, if(is_null(note), -1, length(note)))", inputs=inputs)
    assert validate_definition(logic) == []
    assert [
        evaluate_definition(logic, value)["outputs"]["value"]
        for value in ({}, {"note": None}, {"note": ""}, {"note": "ok"})
    ] == [-2, -1, 0, 2]
    fallback = definition('length(coalesce(note, "fallback"))', inputs=inputs)
    assert evaluate_definition(fallback, {})["outputs"] == {"value": 8}
    assert evaluate_definition(fallback, {"note": ""})["outputs"] == {"value": 0}
    assert evaluate_definition(fallback, {"note": False})["code"] == "invalid_input"


def test_lazy_evaluation_and_strict_static_types():
    lazy = definition('if(true,1.00,div(4.00,0.00,2,"half_even"))', kind="decimal")
    result = evaluate_definition(lazy, {})
    assert result["outputs"] == {"value": "1.00"}
    assert result["budget"] == {"operations": 3}
    boolean = definition('false and div(1.0,0.0,2,"half_even") > 0.0', kind="boolean")
    assert evaluate_definition(boolean, {})["outputs"] == {"value": False}
    strict = definition("if(true,1.0,2)", kind="decimal")
    assert validate_definition(strict)[0]["code"] == "type_mismatch"
    integer = definition("n + 1", inputs=[{"name": "n", "type": "integer"}])
    for value in (True, 1.0, 2**53):
        response = evaluate_definition(integer, {"n": value})
        assert (response["kind"], response["code"], response["field"]) == (
            "input_error",
            "invalid_input",
            "n",
        )
    assert evaluate_definition(integer, {})["code"] == "missing_required"
    assert evaluate_definition(integer, {"n": 1, "secret_sentinel": 11})["code"] == "invalid_input"
    assert "secret_sentinel" not in encoded(
        evaluate_definition(integer, {"n": 1, "secret_sentinel": 11})
    )


def test_dates_order_without_string_coercion():
    logic = definition('date("2025-02-28") < date("2025-03-01")', kind="boolean")
    assert evaluate_definition(logic, {})["outputs"] == {"value": True}
    bad = definition('date("2025-02-28") < "2025-03-01"', kind="boolean")
    assert validate_definition(bad)[0]["code"] == "type_mismatch"
    with pytest.raises(ValueError, match="outside its declared type"):
        parse_expression('date("2025-02-29")')


def test_analysis_proves_affine_integer_switch_and_otherwise():
    inputs = [
        {"name": "age", "type": "integer"},
        {"name": "tier", "type": "string", "nullable": True},
    ]
    program = table_program(
        [
            row("ask", "is_null(tier)", "1"),
            row("elapsed", 'not(is_null(tier)) and tier == "standard" and remaining <= 0', "2"),
            row("within", 'not(is_null(tier)) and tier == "standard" and remaining > 0', "3"),
        ],
        inputs=inputs,
    )
    program["constraints"] = {"age": {"minimum": 0}}
    program["derived"] = [
        {
            "id": "derive",
            "name": "remaining",
            "expr": parse_expression("60-age", id_prefix="minutes"),
        }
    ]
    assert analyze_table(program) == {
        "status": "proven",
        "analyzer": "unique/1",
        "issues": [],
        "otherwise_reachable": True,
    }
    assert evaluate_definition(program, {"age": 59, "tier": "standard"})["outputs"]["value"] == 3
    assert evaluate_definition(program, {"age": 60, "tier": "standard"})["outputs"]["value"] == 2
    assert evaluate_definition(program, {"age": 111, "tier": None})["outputs"]["value"] == 1
    assert evaluate_definition(program, {"age": 3, "tier": ""})["outputs"]["value"] == -1


def test_unreachable_row_and_exhaustive_table():
    rows = [row("positive", "x >= 0", "1"), row("nonnegative", "x < 0", "2")]
    program = table_program(rows, inputs=[{"name": "x", "type": "integer"}])
    assert analyze_table(program)["otherwise_reachable"] is False
    program["constraints"] = {"x": {"minimum": 0}}
    analysis = analyze_table(program)
    assert analysis["otherwise_reachable"] is False
    assert analysis["status"] == "defect"
    assert [(issue["code"], issue["clause_id"]) for issue in analysis["issues"]] == [
        ("unreachable_decision", "nonnegative")
    ]


def test_opaque_row_does_not_mask_proven_overlap_and_passing_examples():
    program = table_program(
        [
            row("rowa", "x >= 0 and x <= 10", "1"),
            row("rowb", "x >= 5 and x <= 15", "1"),
            row("rowc", "x > 20 and length(s) > 0", "1"),
        ],
        inputs=[{"name": "x", "type": "integer"}, {"name": "s", "type": "string"}],
    )
    program["cases"] = [
        {
            "id": f"at-{x}",
            "inputs": {"x": x, "s": "yes"},
            "expect": {"kind": "output", "outputs": {"value": 1 if x >= 0 else -1}},
        }
        for x in (1, 12, 21, -1)
    ]
    report = run_cases(program)
    assert report["passed"]
    assert report["coverage"] == {"rows": ["rowa", "rowb", "rowc"], "otherwise": True}
    assert report["analysis"]["status"] == "defect"
    assert [entry["clause_id"] for entry in report["analysis"]["issues"]] == ["rowa", "rowb"]
    result = evaluate_definition(program, {"x": 7, "s": "yes"})
    assert result["code"] == "ambiguous_decision"
    program["table"]["rows"].reverse()
    assert evaluate_definition(program, {"x": 7, "s": "yes"}) == result
    assert analyze_table(program) == report["analysis"]


def test_opaque_predicate_produces_inconclusive_analysis():
    program = table_program(
        [row("has-text", "length(s) > 0", "1")], inputs=[{"name": "s", "type": "string"}]
    )
    assert analyze_table(program)["status"] == "inconclusive"
    assert evaluate_definition(program, {"s": ""})["explanation"]["selected_row"] == "otherwise"


def test_losing_table_output_never_evaluates():
    logic = table_program(
        [
            row("empty", "is_null(x)", "0"),
            row("number", "not(is_null(x))", "to_integer(x)"),
        ],
        inputs=[{"name": "x", "type": "string", "format": "decimal", "nullable": True}],
        otherwise='to_integer(div(1.0,0.0,2,"half_even"))',
    )
    assert evaluate_definition(logic, {"x": None})["outputs"] == {"value": 0}
    assert evaluate_definition(logic, {"x": "2.0"})["outputs"] == {"value": 2}
    failure = evaluate_definition(logic, {"x": "3.5"})
    assert failure["code"] == "type_mismatch"
    assert failure["clause_id"] == "number.out.1"
    assert failure["explanation"]["selected_row"] == "number"


def test_error_expectations_do_not_credit_selected_row_coverage():
    program = table_program(
        [
            row("row", "true", 'to_integer(div(1.0,0.0,2,"half_even"))'),
        ]
    )
    program["cases"] = [
        {
            "id": "error",
            "inputs": {},
            "expect": {
                "kind": "evaluation_error",
                "code": "divide_by_zero",
                "clause_id": "row.out.2",
            },
        }
    ]
    report = run_cases(program)
    assert report["passed"]
    assert report["coverage"] == {"rows": [], "otherwise": False}
    bad_case = deepcopy(program["cases"])
    bad_case[0]["expect"]["message"] = "not an outcome key"
    with pytest.raises(ValueError):
        run_cases(program, bad_case)


def test_invalid_and_unavailable_definitions_do_not_execute():
    future = definition("true")
    future["evaluator"] = "workflow-studio.eval/123"
    assert validate_definition(future) == []
    assert evaluate_definition(future, {})["code"] == "unsupported_evaluator"
    assert analyze_table(future)["status"] == "inconclusive"
    unknown = definition("0")
    unknown["outputs"]["value"] = {"id": "unknown", "op": "launch", "args": []}
    assert evaluate_definition(unknown, {})["code"] == "invalid_definition"


@pytest.mark.parametrize(
    "source",
    [
        '__import__("os")',
        "location[0]",
        'open("/tmp/x")',
        "x; y",
        "1e3",
        "and(true)",
        'round(1.0,7,"half_up")',
        'round(1.0,2,"bankers")',
        "(" * 1000 + "1" + ")" * 1000,
        " + ".join(["1"] * 512),
        "concat(" + ",".join(['""'] * 512) + ")",
        " " * 8193,
    ],
)
def test_parser_rejects_unsupported_and_excessive_syntax(source):
    with pytest.raises(ValueError):
        parse_expression(source)


def test_parser_precedence_and_stable_bounded_ids():
    result = parse_expression(" 60 - x * 2 ", id_prefix="discount")
    assert result == {
        "op": "sub",
        "id": "discount.1",
        "args": [
            {"op": "literal", "type": "integer", "value": 60, "id": "discount.2"},
            {
                "op": "mul",
                "id": "discount.3",
                "args": [
                    {"op": "ref", "name": "x", "id": "discount.4"},
                    {"op": "literal", "type": "integer", "value": 2, "id": "discount.5"},
                ],
            },
        ],
    }
    assert parse_expression('ref("null")')["op"] == "ref"
