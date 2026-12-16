"""Deterministic validation, evaluation and example testing for workflow-studio.logic/1."""

import operator
from decimal import Decimal
from typing import Any

from workflow_studio_sdk.contracts import check_payload, check_value, encoded
from workflow_studio_sdk.logic_contract import (
    LOGIC_PAYLOAD_MAX_BYTES,
    DuplicateReferenceKey,
    logic_fields,
    validate_case_batch,
    validate_definition_shape,
)

from .logic_engine_json import TableAnalysis, WireObject
from .logic_engine_numeric import (
    Exact,
    Failure,
    arithmetic,
    checked_integer,
    decimal_wire,
    rounded,
)
from .logic_engine_parser import parse_expression as parse_expression
from .logic_engine_types import Facts, Type, Types, assignable, guard, schema_type

EVALUATOR = "workflow-studio.eval/1"
ANALYZER = "unique/1"
MAX_OPERATIONS = 10_000
EXPLANATION_BYTES = 64 * 1024
EXPLANATION_ENTRIES = 200
MISSING = object()
COMPARISONS = {
    "eq": operator.eq,
    "ne": operator.ne,
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
}
MESSAGES = {
    "type_mismatch": "Expression type or presence does not match its use.",
    "invalid_definition": "Definition violates the bounded logic contract.",
    "duplicate_lookup_key": "Reference table keys must be unique.",
    "unsupported_evaluator": "The pinned evaluator is unavailable.",
}


def issue(failure: Failure) -> dict[str, str]:
    return {
        **failure.details,
        "message": MESSAGES.get(
            failure.details["code"], "Definition does not meet the logic contract."
        ),
    }


def typed_value(value: Any, kind: Type) -> Any:
    if value is None:
        return value
    if kind.kind == "decimal":
        return Exact(Decimal(value), value)
    if kind.kind == "array":
        assert kind.item is not None
        return [typed_value(item, kind.item) for item in value]
    if kind.kind == "object":
        return {
            name: typed_value(value[name], field) for name, field in kind.fields if name in value
        }
    return value


class WireBudget:
    def __init__(self, limit: int) -> None:
        self.remaining = limit

    def spend(self, count: int) -> None:
        self.remaining -= count
        if self.remaining < 0:
            raise Failure("budget_exceeded")

    def key(self, name: str) -> None:
        self.spend(len(encoded(name)) + 1)

    def value(self, value: Any) -> Any:
        if isinstance(value, Exact):
            value = decimal_wire(value)
        if isinstance(value, dict):
            self.spend(2 + max(0, len(value) - 1))
            result = {}
            for name, item in value.items():
                self.key(name)
                result[name] = self.value(item)
            return result
        if isinstance(value, list):
            self.spend(2 + max(0, len(value) - 1))
            return [self.value(item) for item in value]
        if type(value) not in {str, int, float, bool, type(None)}:
            raise Failure("invalid_input")
        if isinstance(value, str):
            self.spend(len(value))
            self.spend(len(encoded(value)) - len(value))
        else:
            self.spend(len(encoded(value)))
        return value


def comparable(value: Any) -> Any:
    return value.value if isinstance(value, Exact) else value


class Program:
    def __init__(self, definition: WireObject) -> None:
        self.definition = definition
        try:
            validate_definition_shape(definition)
            if definition["evaluator"] != EVALUATOR:
                raise Failure("unsupported_evaluator")
            self.inputs = logic_fields(definition, "inputs")
            self.outputs = logic_fields(definition, "outputs")
            self.checker = Types(self.inputs, definition.get("references", {}))
        except DuplicateReferenceKey:
            raise Failure("duplicate_lookup_key") from None
        except (TypeError, ValueError, RecursionError):
            raise Failure("invalid_definition") from None

        self.references = {}
        for name, table in definition.get("references", {}).items():
            key, row_type = self.checker.references[name]
            rows = {}
            for row in table["rows"]:
                typed = typed_value(row, row_type)
                row_key = comparable(typed[key])
                if row_key in rows:
                    raise Failure("duplicate_lookup_key")
                rows[row_key] = typed
            self.references[name] = rows

        self.targets = {field.name: schema_type(field) for field in self.outputs}
        for entry in definition["derived"]:
            result = self.checker.infer(entry["expr"])
            if result.optional:
                raise Failure("type_mismatch", entry["expr"]["id"], entry["name"])
            self.checker.env[entry["name"]] = result
        self.rows = sorted((definition["table"] or {}).get("rows", []), key=lambda row: row["id"])
        if definition["table"] is not None:
            otherwise_facts: Facts = frozenset()
            for row in self.rows:
                condition = row["when"]
                if self.checker.infer(condition) != Type("boolean"):
                    raise Failure("type_mismatch", condition["id"])
                self.check_outputs(row["outputs"], guard(condition, True))
                otherwise_facts |= guard(condition, False)
            self.check_outputs(definition["table"]["otherwise"], otherwise_facts)
        self.check_outputs(definition["outputs"], frozenset())

    def check_outputs(self, expressions: dict[str, WireObject], facts: Facts) -> None:
        for name, expr in sorted(expressions.items()):
            source = self.checker.infer(expr, facts)
            if source.optional or not assignable(source, self.targets[name]):
                raise Failure("type_mismatch", expr["id"], name)

    def input_environment(self, inputs: WireObject) -> WireObject:
        if type(inputs) is not dict:
            raise Failure("invalid_input")
        fields = {field.name: field for field in self.inputs}
        if inputs.keys() - fields.keys():
            raise Failure("invalid_input")
        environment = {}
        wire = WireBudget(LOGIC_PAYLOAD_MAX_BYTES)
        wire.spend(2 + max(0, len(inputs) - 1))
        for name, field in sorted(fields.items()):
            if name not in inputs:
                if field.required:
                    raise Failure("missing_required", field=name)
                continue
            value = inputs[name]
            try:
                wire.key(name)
                wire.value(value)
                check_value(field, value)
                minimum = self.definition["constraints"].get(name, {}).get("minimum")
                if value is not None and minimum is not None and value < minimum:
                    raise ValueError
                environment[name] = typed_value(value, schema_type(field))
            except (Failure, TypeError, ValueError, RecursionError, OverflowError):
                raise Failure("invalid_input", field=name) from None
        try:
            check_payload(self.inputs, inputs)
        except (TypeError, ValueError, RecursionError):
            raise Failure("invalid_input") from None
        return environment


class Evaluation:
    def __init__(self, program: Program) -> None:
        self.program = program
        self.operations = 0
        self.entries: list[WireObject] = []
        self.explanation_bytes = 256
        self.selected: str | None = None
        self.truncated = False

    def charge(self) -> None:
        if self.operations >= MAX_OPERATIONS:
            raise Failure("budget_exceeded")
        self.operations += 1

    def explain(self, clause_id: str, value: Any, **data: str) -> None:
        if self.truncated:
            return
        if len(self.entries) >= EXPLANATION_ENTRIES:
            self.truncated = True
            return
        entry: WireObject = {"clause_id": clause_id, **data}
        try:
            entry["value"] = WireBudget(EXPLANATION_BYTES - self.explanation_bytes).value(value)
        except Failure as error:
            if error.details["code"] == "budget_exceeded":
                self.truncated = True
                return
            # An exact intermediate need not fit on the V1 wire.
            entry["value_omitted"] = True
        cost = len(encoded(entry).encode()) + 1
        if self.explanation_bytes + cost > EXPLANATION_BYTES:
            self.truncated = True
            return
        self.explanation_bytes += cost
        self.entries.append(entry)

    def execute(self, expr: WireObject, env: dict[str, Any], *, record: bool = True) -> Any:
        try:
            self.charge()
            value = self._execute(expr, env)
            if (
                record
                and expr["op"] not in {"ref", "literal"}
                and not isinstance(value, (dict, list))
            ):
                self.explain(expr["id"], value)
            return value
        except Failure as error:
            error.details.setdefault("clause_id", expr["id"])
            raise

    def _execute(self, expr: WireObject, env: dict[str, Any]) -> Any:
        op, args = expr["op"], expr.get("args", [])
        if op == "ref":
            return env.get(expr["name"], MISSING)
        if op == "literal":
            return typed_value(expr["value"], Type(expr["type"]))
        if op == "if":
            branch = 1 if self.execute(args[0], env) else 2
            return self.execute(args[branch], env)
        if op in {"and", "or"}:
            results = (self.execute(arg, env) for arg in args)
            return all(results) if op == "and" else any(results)
        if op in {"missing", "is_null", "coalesce"}:
            value = self.execute(args[0], env)
            if op == "missing":
                return value is MISSING
            if op == "is_null":
                return value is None
            return self.execute(args[1], env) if value is None or value is MISSING else value
        if op in {"map", "filter"}:
            source = self.execute(args[0], env)
            result = []
            for element in source:
                value = self.execute(args[1], {**env, expr["field"]: element})
                if op == "map":
                    result.append(value)
                elif value:
                    result.append(element)
            return result
        values = [self.execute(arg, env) for arg in args]
        first = values[0]
        if op in {"add", "sub", "mul"}:
            return arithmetic(op, first, values[1])
        if op in {"div", "round"}:
            return rounded(
                first, values[1] if op == "div" else None, expr["scale"], expr["rounding"]
            )
        if op in COMPARISONS:
            return COMPARISONS[op](comparable(first), comparable(values[1]))
        if op == "not":
            return not first
        if op == "in":
            return comparable(first) in [comparable(value) for value in values[1:]]
        if op == "concat":
            if sum(map(len, values)) > 2_000:
                raise Failure("budget_exceeded")
            return "".join(values)
        if op == "length":
            return len(first)
        if op == "to_decimal":
            return Exact(Decimal(first))
        if op == "to_integer":
            numerator, denominator = first.value.as_integer_ratio()
            if denominator != 1:
                raise Failure("type_mismatch")
            return checked_integer(numerator)
        if op == "field":
            return first[expr["field"]]
        if op == "set_field":
            return {**first, expr["field"]: values[1]}
        if op == "lookup":
            try:
                return self.program.references[expr["table"]][comparable(first)]
            except KeyError:
                raise Failure("missing_lookup") from None
        if op == "sum":
            kind = self.program.checker.types[expr["id"]]
            total = Exact(Decimal(0)) if kind.kind == "decimal" else 0
            for value in first:
                self.charge()
                total = arithmetic("add", total, value)
            return total
        if op == "group_sum":
            group, amount = expr["field"], expr["value_field"]
            totals: dict[str, int | Exact] = {}
            for row in first:
                self.charge()
                currency = row[group]
                total = totals.get(currency, Exact(Decimal(0)))
                totals[currency] = arithmetic("add", total, row[amount])
            return [{group: currency, amount: total} for currency, total in totals.items()]
        if op == "missing_ids":
            attached = set()
            for row in values[1]:
                self.charge()
                attached.add(row[expr["field"]])
            result = []
            for name in first:
                self.charge()
                if name not in attached:
                    result.append(name)
            return result
        raise Failure("invalid_definition")

    def derived(self, env: dict[str, Any]) -> None:
        for entry in self.program.definition["derived"]:
            value = self.execute(entry["expr"], env, record=False)
            env[entry["name"]] = value
            self.explain(entry["expr"]["id"], value, field=entry["name"])

    def evaluate(self, inputs: WireObject) -> WireObject:
        kind = "input_error"
        try:
            env = self.program.input_environment(inputs)
            kind = "evaluation_error"
            self.derived(env)
            expressions = dict(self.program.definition["outputs"])
            table = self.program.definition["table"]
            if table is not None:
                matches = []
                for row in self.program.rows:
                    value = self.execute(row["when"], env, record=False)
                    self.explain(row["when"]["id"], value, row_id=row["id"])
                    if value:
                        matches.append(row)
                if len(matches) > 1:
                    raise Failure("ambiguous_decision", clause_id=matches[1]["id"])
                self.selected = matches[0]["id"] if matches else "otherwise"
                expressions.update(matches[0]["outputs"] if matches else table["otherwise"])
            schemas = {field.name: field for field in self.program.outputs}
            outputs = {}
            wire = WireBudget(LOGIC_PAYLOAD_MAX_BYTES)
            wire.spend(2 + max(0, len(expressions) - 1))
            for name, expr in sorted(expressions.items()):
                try:
                    wire.key(name)
                    value = wire.value(self.execute(expr, env, record=False))
                    check_value(schemas[name], value)
                except Failure as error:
                    error.details.setdefault("clause_id", expr["id"])
                    error.details.setdefault("field", name)
                    raise
                except (TypeError, ValueError):
                    raise Failure("type_mismatch", expr["id"], name) from None
                outputs[name] = value
                self.explain(expr["id"], value, field=name)
            try:
                check_payload(self.program.outputs, outputs)
            except ValueError:
                raise Failure("type_mismatch") from None
            result = {"kind": "output", "outputs": outputs}
        except Failure as error:
            result = {"kind": kind, **error.details}
        return {
            **result,
            "explanation": {
                "entries": self.entries,
                "selected_row": self.selected,
                "truncated": self.truncated,
            },
            "budget": {"operations": self.operations},
        }


def validate_definition(definition: WireObject) -> list[dict[str, str]]:
    try:
        Program(definition)
    except Failure as failure:
        if failure.details["code"] != "unsupported_evaluator":
            return [issue(failure)]
    return []


def _invalid_evaluation(code: str, **details: str) -> WireObject:
    return {
        "kind": "evaluation_error",
        "code": code,
        **details,
        "explanation": {"entries": [], "selected_row": None, "truncated": False},
        "budget": {"operations": 0},
    }


def evaluate_definition(definition: WireObject, inputs: WireObject) -> WireObject:
    try:
        program = Program(definition)
    except Failure as failure:
        return _invalid_evaluation(**failure.details)
    return Evaluation(program).evaluate(inputs)


def _unavailable_analysis(failure: Failure) -> TableAnalysis:
    return {
        "status": "inconclusive"
        if failure.details["code"] == "unsupported_evaluator"
        else "defect",
        "analyzer": ANALYZER,
        "issues": [issue(failure)],
        "otherwise_reachable": None,
    }


def analyze_table(definition: WireObject) -> TableAnalysis:
    from .logic_engine_analysis import analyze

    try:
        program = Program(definition)
    except Failure as failure:
        return _unavailable_analysis(failure)
    return analyze(program)


def test_definition(
    definition: WireObject,
    cases: list[WireObject] | None = None,
    *,
    compare_existing: bool = False,
) -> WireObject:
    batch = definition.get("cases", []) if cases is None and type(definition) is dict else cases
    if batch is None:
        batch = []
    if cases is not None:
        validate_case_batch(cases, None if compare_existing else definition)

    from .logic_engine_analysis import analyze

    program = None
    failure = None
    try:
        program = Program(definition)
        analysis = analyze(program)
    except Failure as invalid:
        failure = invalid
        analysis = _unavailable_analysis(invalid)
    results = []
    covered = set()
    if failure is not None and failure.details["code"] != "unsupported_evaluator":
        batch = []
    for case in batch:
        expect = case["expect"]
        if failure is not None:
            actual = _invalid_evaluation(**failure.details)
        else:
            assert program is not None
            actual = Evaluation(program).evaluate(case["inputs"])
        passed = not failure and _matches(expect, actual)
        if passed and actual["kind"] == "output":
            selected = actual["explanation"]["selected_row"]
            if selected is not None:
                covered.add(selected)
        results.append(
            {"id": case["id"], "passed": bool(passed), "expect": expect, "actual": actual}
        )

    return {
        "passed": failure is None and all(result["passed"] for result in results),
        "cases": results,
        "coverage": {"rows": sorted(covered - {"otherwise"}), "otherwise": "otherwise" in covered},
        "analysis": analysis,
    }


def _matches(expect: WireObject, actual: WireObject) -> bool:
    if expect.get("kind") != actual["kind"]:
        return False
    if actual["kind"] == "output":
        return set(expect) == {"kind", "outputs"} and encoded(expect["outputs"]) == encoded(
            actual["outputs"]
        )
    return (
        "code" in expect
        and not expect.keys() - {"kind", "code", "field", "clause_id"}
        and all(actual.get(name) == value for name, value in expect.items())
    )
