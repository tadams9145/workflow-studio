"""A small interpreter for the one subset of Kusto that the audit anchor alert rules use.

It exists so that the rules' own query text can be run, in a test, against synthetic rows. It
is NOT Kusto. It runs `where`, `extend`, `summarize` with `min`, `dcount` and `count`, `order by`,
`print`, `let ... = toscalar(...)`, and the functions `prev`, `coalesce`, `parse_json`,
`tostring` and `todatetime`, and refuses everything else. Where the real service could differ
(the order of rows with equal keys, how a null sorts, how a window is applied), the
interpreter is deliberately hostile or explicit, and the tests that depend on it say so. Nothing
here proves what the real service does with these queries: that is operator validation.

Times are numbers of seconds, and a `TimeGenerated` is compared with the rule's window the way
a scheduled query rule is assumed to apply it: only rows whose `TimeGenerated` lies in
(now - window, now] are visible to the query.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

Row = dict[str, Any]


class Unsupported(Exception):
    """The query uses something this interpreter does not run. Never a silent pass."""


class _Json(dict):
    """The value of `parse_json`: `.time` reads the key, and a missing key is null."""

    def __missing__(self, name: str) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return self.get(name)


def _parse_json(value: Any) -> Any:
    try:
        parsed = json.loads(value) if isinstance(value, str) and value else None
    except ValueError:
        return None
    return _Json(parsed) if isinstance(parsed, dict) else None


def _tostring(value: Any) -> str:
    return "" if value is None else str(value)


def _todatetime(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC).timestamp()
    except ValueError:
        return None


def _coalesce(*values: Any) -> Any:
    return next((value for value in values if value is not None), None)


_FUNCTIONS = {
    "parse_json": _parse_json,
    "tostring": _tostring,
    "todatetime": _todatetime,
    "coalesce": _coalesce,
}


def split_top_level(text: str, separator: str) -> list[str]:
    """Split on a separator that is not inside brackets or a quoted string."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    quote: str | None = None
    for char in text:
        if quote:
            current.append(char)
            quote = None if char == quote else quote
            continue
        if char in "'\"":
            quote = char
            current.append(char)
            continue
        depth += char in "(["
        depth -= char in ")]"
        if char == separator and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    parts.append("".join(current).strip())
    return parts


def _evaluate(expression: str, row: Row, variables: dict[str, Any]) -> Any:
    """A comparison or arithmetic over a row's columns. A comparison with a null is false, and a
    member of a null is null, as in Kusto, instead of an error."""
    names = {**variables, **row, **_FUNCTIONS}
    try:
        return eval(expression, {"__builtins__": {}}, names)  # the repository's own query text
    except (TypeError, AttributeError):
        return None


def _where(rows: list[Row], condition: str, variables: dict[str, Any]) -> list[Row]:
    return [row for row in rows if _evaluate(condition, row, variables) is True]


def _extend(rows: list[Row], clause: str, variables: dict[str, Any]) -> list[Row]:
    assignments = []
    for item in split_top_level(clause, ","):
        name, _, expression = item.partition("=")
        assignments.append((name.strip(), expression.strip()))
    out = [dict(row) for row in rows]
    for name, expression in assignments:
        call = re.fullmatch(r"prev\((\w+)\)", expression)
        for index, row in enumerate(out):
            if call:
                row[name] = out[index - 1][call.group(1)] if index else None
            else:
                row[name] = _evaluate(expression, row, variables)
    return out


def _order(rows: list[Row], clause: str) -> list[Row]:
    keys = []
    for item in split_top_level(clause, ","):
        name, _, direction = item.partition(" ")
        if direction.strip() not in ("asc", "desc"):
            raise Unsupported("order by needs an explicit direction")
        keys.append((name.strip(), direction.strip() == "desc"))
    out = list(rows)
    # A stable sort from the last key to the first. A null sorts first when ascending, as Kusto
    # does by default.
    for name, descending in reversed(keys):
        out.sort(
            key=lambda row: (row[name] is not None, row[name] if row[name] is not None else 0),
            reverse=descending,
        )
    return out


def _summarize(rows: list[Row], clause: str) -> list[Row]:
    grouping: list[str] = []
    if " by " in clause:
        clause, _, by = clause.partition(" by ")
        grouping = [name.strip() for name in split_top_level(by, ",")]
    clause = clause.strip()
    if clause == "count()":
        aggregate = ("count_", "count", None)
    else:
        match = re.fullmatch(r"(\w+) = (min|dcount)\((\w+)\)", clause)
        if not match:
            raise Unsupported(f"summarize {clause}")
        aggregate = (match.group(1), match.group(2), match.group(3))
    groups: dict[tuple, list[Row]] = {}
    for row in rows:
        groups.setdefault(tuple(row[name] for name in grouping), []).append(row)
    if not grouping and not groups:
        groups[()] = []
    out = []
    for key, members in groups.items():
        row = dict(zip(grouping, key, strict=True))
        name, kind, column = aggregate
        if kind == "count":
            row[name] = len(members)
        elif kind == "min":
            values = [member[column] for member in members if member[column] is not None]
            row[name] = min(values) if values else None
        else:
            row[name] = len({member[column] for member in members if member[column] is not None})
        out.append(row)
    return out


def _pipeline(query: str, tables: dict[str, list[Row]], variables: dict[str, Any]) -> list[Row]:
    stages = split_top_level(query, "|")
    head, rest = stages[0], stages[1:]
    if head.startswith("print "):
        name, _, expression = head[len("print ") :].partition("=")
        rows: list[Row] = [{name.strip(): _evaluate(expression.strip(), {}, variables)}]
    elif head in tables:
        rows = [dict(row) for row in tables[head]]
    else:
        raise Unsupported(f"source {head}")
    for stage in rest:
        operator, _, argument = stage.partition(" ")
        if operator == "where":
            rows = _where(rows, argument, variables)
        elif operator == "extend":
            rows = _extend(rows, argument, variables)
        elif operator == "summarize":
            rows = _summarize(rows, argument)
        elif stage.startswith("order by "):
            rows = _order(rows, stage[len("order by ") :])
        else:
            raise Unsupported(f"operator {operator}")
    return rows


def run(query: str, table_name: str, rows: list[Row], *, now: float, window: float) -> list[Row]:
    """The rows a rule's query returns at `now`, over rows visible in its window."""
    visible = [row for row in rows if now - window < row["TimeGenerated"] <= now]
    tables = {table_name: visible}
    let = re.fullmatch(r"let (\w+) = toscalar\((.*)\); (.*)", query.strip(), re.DOTALL)
    variables: dict[str, Any] = {}
    if let:
        inner = _pipeline(let.group(2), tables, {})
        variables[let.group(1)] = next(iter(inner[0].values())) if inner else None
        query = let.group(3)
    return _pipeline(query, tables, variables)


def duration(text: str) -> int:
    """An ISO 8601 duration of hours and minutes, as the rules write them."""
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?", text)
    if not match or not any(match.groups()):
        raise Unsupported(f"duration {text}")
    return int(match.group(1) or 0) * 3600 + int(match.group(2) or 0) * 60
