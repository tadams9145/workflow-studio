"""Create reviewable candidate data from a bounded text import or an offline provider."""

import csv
import hashlib
import io
import re
from collections.abc import Iterator
from copy import deepcopy
from typing import Any

from pydantic import TypeAdapter
from workflow_studio_sdk.contracts import Name, digest, encoded, loads_document, safe_field

from .logic_engine import Program, analyze_table, validate_definition
from .logic_engine_numeric import Failure
from .logic_engine_parser import parse_expression

_ROW_ID = TypeAdapter(Name)
_CELL = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,4}")
_TOKEN = re.compile(
    r"\s*(<>|>=|<=|[A-Za-z][A-Za-z0-9_.]*|(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|[+*(),<>=-])"
)
_JSON = dict[str, Any]


class Problem(Exception):
    def __init__(self, status: str, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(code)


def _mapping(message: str) -> Problem:
    return Problem("needs_mapping", "mapping_required", message)


def _unsupported(message: str) -> Problem:
    return Problem("unsupported", "unsupported_source", message)


def _conflict(message: str) -> Problem:
    return Problem("conflict", "source_conflict", message)


def _source_digest(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _report(definition: _JSON, source: str, provider: str | None = None) -> _JSON:
    if len(source.encode("utf-8")) > 65536 or len(encoded(definition)) > 256 * 1024:
        raise ValueError("Source exceeds its bounded preview size.")
    return {
        "base_digest": digest(definition),
        "source_digest": _source_digest(source),
        "status": "ready",
        "proposal": None,
        "questions": [],
        "diagnostics": [],
        "provider": provider,
        "summary": "",
    }


def _failure(report: _JSON, issue: Problem) -> _JSON:
    report.update(
        status=issue.status,
        diagnostics=[{"code": issue.code, "message": issue.message}],
        summary=issue.message,
    )
    return report


def _propose(report: _JSON, draft: _JSON, label: str) -> _JSON:
    draft["provenance"] = {"source": label, "source_digest": report["source_digest"]}
    if validate_definition(draft):
        raise _conflict("The mapped program does not fit the declared field types or limits.")
    analysis = analyze_table(draft)
    if analysis["status"] == "defect":
        raise _conflict("The proposed rows overlap or contain an unreachable row.")
    if analysis["status"] == "inconclusive":
        report["questions"].append("Which boundary cases should confirm that only one row matches?")
    report["proposal"] = draft
    return report


def _spreadsheet(source: str, cells: dict[str, str], names: set[str], prefix: str) -> _JSON:
    if not source.startswith("=") or len(source.encode()) > 8192:
        raise _unsupported("Supply one formula beginning with = and at most 8192 bytes.")
    if any(
        not _CELL.fullmatch(cell) or name not in names or not safe_field(name)
        for cell, name in cells.items()
    ):
        raise _mapping("Map each cell reference to an available field.")
    expression = source[1:].strip()
    rounded = re.fullmatch(r"ROUND\((.+),\s*([0-6])\)", expression, re.I)
    scale = None
    if rounded:
        expression, scale = rounded.groups()
        division = re.fullmatch(r"\s*([A-Za-z]+[0-9]+)\s*/\s*([A-Za-z]+[0-9]+)\s*", expression)
        if division:
            left, right = (cells.get(cell.upper()) for cell in division.groups())
            if left is None or right is None:
                raise _mapping("Map each referenced cell before converting division.")
            return parse_expression(
                f'div(ref("{left}"),ref("{right}"),{scale},"half_up")', id_prefix=prefix
            )
    converted: list[str] = []
    index = 0
    while index < len(expression):
        token = _TOKEN.match(expression, index)
        if not token:
            raise _unsupported(
                "Workbook links, ranges, macros and this formula syntax are unsupported."
            )
        text = token.group(1)
        index = token.end()
        if len(converted) >= 512:
            raise _unsupported("This formula exceeds the token limit.")
        upper = text.upper()
        if _CELL.fullmatch(upper):
            if upper not in cells:
                raise _mapping("Map each referenced cell before preview.")
            converted.append(f'ref("{cells[upper]}")')
        elif upper in {"IF", "AND", "OR", "NOT", "TRUE", "FALSE"}:
            converted.append(upper.lower())
        elif text[0].isalpha():
            raise _unsupported(
                "Named ranges, macros, volatile and unlisted functions require manual authoring."
            )
        else:
            converted.append({"=": "==", "<>": "!="}.get(text, text))
    body = " ".join(converted)
    if scale is not None:
        body = f'round({body},{scale},"half_up")'
    try:
        return parse_expression(body, id_prefix=prefix)
    except ValueError:
        raise _unsupported("The formula falls outside the supported expression subset.") from None


def _read_rows(source: str, fmt: str) -> list[_JSON]:
    if fmt == "csv_table":
        reader = csv.reader(io.StringIO(source, newline=""), strict=True)
        header = next(reader, None)
        if not header or len(header) > 25 or len(set(header)) != len(header):
            raise _conflict("Use unique column headings and no more than 25 columns.")
        rows: list[_JSON] = []
        for row in reader:
            if len(row) != len(header) or len(rows) >= 50:
                raise _conflict("Use at most 50 rows, each matching every column heading.")
            rows.append(dict(zip(header, row, strict=True)))
    else:
        wrapped = loads_document('{"rows":' + source + "}", max_bytes=65548, max_depth=8)
        if set(wrapped) != {"rows"}:
            raise _unsupported("Supply one JSON array of rows.")
        rows = wrapped["rows"]
    if (
        not isinstance(rows, list)
        or not 1 <= len(rows) <= 50
        or any(type(r) is not dict for r in rows)
    ):
        raise _unsupported("Supply one to 50 tabular records.")
    return rows


def _value(raw: Any, kind: str, csv_input: bool) -> tuple[str, Any]:
    if raw is None or (csv_input and raw == "NULL"):
        return "null", None
    if isinstance(raw, str) and raw.startswith(("=", "@", "http://", "https://", "file://")):
        raise _unsupported("Embedded formulas and external links are unsupported in table cells.")
    if csv_input and isinstance(raw, str):
        if kind == "boolean" and raw in {"true", "false"}:
            raw = raw == "true"
        elif kind == "integer" and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,15})", raw):
            raw = int(raw)
    expected = {"decimal": str, "date": str, "string": str, "boolean": bool, "integer": int}
    if kind not in expected or type(raw) is not expected[kind]:
        raise _mapping("The source value and destination field have incompatible types.")
    return kind, raw


def _table(draft: _JSON, rows: list[_JSON], mapping: _JSON, prefix: str, csv_input: bool) -> None:
    if set(mapping) != {"conditions", "outputs"} or not all(
        type(v) is dict and v for v in mapping.values()
    ):
        raise _mapping("Map at least one condition column and one output column.")
    conditions, outputs = mapping["conditions"], mapping["outputs"]
    if draft["table"] is None:
        raise _mapping("Define an Otherwise result before importing ordinary rows.")
    program = Program(draft)
    if set(conditions) & set(outputs) or "id" in (set(conditions) | set(outputs)):
        raise _mapping("Each column must have one role. Reserve id for the row identity.")
    if set(outputs.values()) != set(draft["table"]["otherwise"]) or len(
        set(outputs.values())
    ) != len(outputs):
        raise _mapping("Map every table output exactly once and preserve common outputs.")
    if not set(conditions.values()) <= set(program.checker.env):
        raise _mapping("Map conditions to declared inputs or derived fields.")
    sequence = 0

    def expr(op: str, **kwargs: Any) -> _JSON:
        nonlocal sequence
        sequence += 1
        return {"id": f"{prefix}-{sequence}", "op": op, **kwargs}

    result = []
    seen = set()
    for row in rows:
        if set(row) != {"id", *conditions, *outputs}:
            raise _mapping("Map every source column and include a unique id column.")
        try:
            row_id = _ROW_ID.validate_python(row["id"], strict=True)
        except ValueError:
            raise _conflict("Each row needs a stable safe id.") from None
        if row_id in seen or row_id == "otherwise":
            raise _conflict("Each ordinary row needs a distinct id.")
        seen.add(row_id)
        predicates = []
        for column, name in conditions.items():
            declared = program.checker.env[name]
            kind, value = _value(row[column], declared.kind, csv_input)

            def ref(name: str = name) -> _JSON:
                return expr("ref", name=name)

            if kind == "null":
                predicate = expr("is_null", args=[ref()])
            else:
                predicate = expr("eq", args=[ref(), expr("literal", type=kind, value=value)])
                if declared.nullable:
                    predicate = expr(
                        "and", args=[expr("not", args=[expr("is_null", args=[ref()])]), predicate]
                    )
            if declared.optional:
                predicate = expr(
                    "and", args=[expr("not", args=[expr("missing", args=[ref()])]), predicate]
                )
            predicates.append(predicate)
        values = {}
        for column, name in outputs.items():
            kind, value = _value(row[column], program.targets[name].kind, csv_input)
            values[name] = expr("literal", type=kind, value=value)
        result.append(
            {
                "id": row_id,
                "when": predicates[0] if len(predicates) == 1 else expr("and", args=predicates),
                "outputs": values,
            }
        )
    draft["table"]["rows"] = result


def import_candidate(definition: _JSON, fmt: str, source: str, mapping: _JSON) -> _JSON:
    report = _report(definition, source)
    try:
        if validate_definition(definition):
            raise _mapping("Complete the base field and program declarations first.")
        draft = deepcopy(definition)
        prefix = "imp-" + report["source_digest"][:12]
        if fmt == "spreadsheet_formula":
            if set(mapping) != {"cells", "target"} or type(mapping["cells"]) is not dict:
                raise _mapping("Choose a derived field and map cell references to fields.")
            checker = Program(draft).checker
            names = {item["name"] for item in draft["inputs"]}
            for item in draft["derived"]:
                if item["name"] == mapping["target"]:
                    item["expr"] = _spreadsheet(source, mapping["cells"], names, prefix)
                    # Spreadsheet text comparison uses different case/collation rules.
                    # Require a numeric comparison even for IF-produced operands.
                    for node in _expressions(item["expr"]):
                        if node["op"] in {"eq", "ne", "lt", "le", "gt", "ge"} and any(
                            checker.infer(arg).kind not in {"integer", "decimal"}
                            for arg in node["args"]
                        ):
                            raise _unsupported("Imported comparisons require two numeric operands.")
                    break
                names.add(item["name"])
            else:
                raise _mapping("Choose an existing derived field to replace.")
            report["summary"] = (
                "Review the converted formula and compare the retained expectations."
            )
        elif fmt in {"csv_table", "json_table"}:
            _table(draft, _read_rows(source, fmt), mapping, prefix, fmt == "csv_table")
            report["summary"] = (
                "Review the replacement ordinary rows. Otherwise and independent examples carry forward."
            )
        else:
            raise _unsupported("Choose CSV, JSON table data or one supported spreadsheet formula.")
        return _propose(report, draft, fmt)
    except Problem as exc:
        return _failure(report, exc)
    except Failure:
        return _failure(
            report, _conflict("The formula operands must match the mapped field types.")
        )
    except (ValueError, TypeError, KeyError, csv.Error, RecursionError):
        return _failure(
            report,
            _unsupported("The supplied source or mappings could not be decoded as bounded data."),
        )


def _expressions(value: Any) -> Iterator[_JSON]:
    if isinstance(value, dict):
        if "op" in value and "id" in value:
            yield value
        for entry in value.values():
            yield from _expressions(entry)
    elif isinstance(value, list):
        for entry in value:
            yield from _expressions(entry)
