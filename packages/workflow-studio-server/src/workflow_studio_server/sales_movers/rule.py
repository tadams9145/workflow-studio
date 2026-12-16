"""Version 1 of the rule that ranks the sales movers, in the Studio's rule language.

One rule does all of section 4 of docs/sales-movers-review/SPECIFICATION.md: the mapping in
force, the change, the rank with its tie-break, the top ten, the remainder, the withheld
values, the benchmark check, the reconciliation and the recommended route. A second person
approves it before any workflow uses it (BU-05).

The rule language builds no new object, so two reference tables each hold one blank row
of the shape the rule returns, and the rule fills in a copy of it. Their keys, `rank` and
`remainder_count`, are overwritten, so the blank rows' zero keys never reach a result.
"""

from typing import Any

from workflow_studio_sdk.contracts import FieldSpec
from workflow_studio_sdk.logic_contract import FrozenLogic, definition_digest

from .corpus import ALL_OTHER, OPEN_END
from .source import ROW, WITHHELD

RULE_ID = "rank-sales-movers"
TOP = 10
BENCHMARK_CHECKS = ("matches", "differs", "not_published")
RECONCILIATIONS = ("balanced", "withheld_values", "unexplained")
WITHHELD_CHECKS = ("none", "missing", "masked", "missing_and_masked")
ROUTES = ("ready_to_issue", "check_findings")

_MOVER_FIELDS = (
    ("rank", "integer"),
    ("product_key", "string"),
    ("product_name", "string"),
    ("prior_volume", "integer"),
    ("current_volume", "integer"),
    ("volume_change", "integer"),
    ("abs_change", "integer"),
)
_TOTAL_FIELDS = (
    "top_ten_change",
    "remainder_count",
    "remainder_change",
    "unattributed_change",
    "unchanged_count",
)


def _schema(field: FieldSpec) -> dict[str, Any]:
    return field.model_dump(mode="json", exclude_defaults=True)


def _fields(pairs: tuple[tuple[str, str], ...]) -> list[dict[str, Any]]:
    return [{"name": name, "type": kind} for name, kind in pairs]


def _enum(name: str, values: tuple[str, ...]) -> dict[str, Any]:
    return {"name": name, "type": "string", "enum": list(values)}


def ranking_rule() -> FrozenLogic:
    """Rank the movers in force for the report date and check them against the benchmark."""
    issued = 0

    def node(op: str, **fields: Any) -> dict[str, Any]:
        nonlocal issued
        issued += 1
        return {"id": f"expr-{issued}", "op": op, **fields}

    def ref(name: str) -> dict[str, Any]:
        return node("ref", name=name)

    def lit(kind: str, value: str | int) -> dict[str, Any]:
        return node("literal", type=kind, value=value)

    def call(op: str, *args: dict[str, Any], **fields: Any) -> dict[str, Any]:
        return node(op, args=list(args), **fields)

    def get(item: str, name: str) -> dict[str, Any]:
        return call("field", ref(item), field=name)

    def each(op: str, source: dict[str, Any], item: str, body: dict[str, Any]) -> dict[str, Any]:
        return node(op, args=[source, body], field=item)

    def count(source: dict[str, Any]) -> dict[str, Any]:
        return call("sum", each("map", source, "unit", lit("integer", 1)))

    def in_force(item: str) -> dict[str, Any]:
        return call(
            "and",
            call("eq", get(item, "group"), lit("string", ALL_OTHER)),
            call("le", get(item, "mapped_from"), ref("report_date")),
            call("lt", ref("report_date"), get(item, "mapped_until")),
        )

    def change(row: str) -> dict[str, Any]:
        return call("sub", get(row, "current_volume"), get(row, "prior_volume"))

    def filled(table: str, values: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
        shape = call("lookup", lit("integer", 0), table=table)
        for name, value in values:
            shape = call("set_field", shape, value, field=name)
        return shape

    def mover(row: str) -> dict[str, Any]:
        size = call(
            "if",
            call("lt", change(row), lit("integer", 0)),
            call("sub", get(row, "prior_volume"), get(row, "current_volume")),
            change(row),
        )
        return filled(
            "mover_shape",
            [
                *((name, get(row, name)) for name, _ in _MOVER_FIELDS[1:5]),
                ("volume_change", change(row)),
                ("abs_change", size),
            ],
        )

    def outranks(other: str, mover: str) -> dict[str, Any]:
        # Written as one choice, so each pair costs the same few operations, tie or not.
        return call(
            "if",
            call("eq", get(other, "abs_change"), get(mover, "abs_change")),
            call("lt", get(other, "product_key"), get(mover, "product_key")),
            call("gt", get(other, "abs_change"), get(mover, "abs_change")),
        )

    def with_rank(mover: str) -> dict[str, Any]:
        ahead = each("filter", ref("moving"), "other", outranks("other", mover))
        rank = call("add", count(ahead), lit("integer", 1))
        return call("set_field", ref(mover), rank, field="rank")

    def ranked(compare: str) -> dict[str, Any]:
        return each(
            "filter",
            ref("ranked"),
            "mover",
            call(compare, get("mover", "rank"), lit("integer", TOP)),
        )

    def total(name: str) -> dict[str, Any]:
        return call("sum", each("map", ref(name), "mover", get("mover", "volume_change")))

    def of_status(status: str) -> dict[str, Any]:
        return count(
            each(
                "filter",
                ref("withheld_now"),
                "item",
                call("eq", get("item", "status"), lit("string", status)),
            )
        )

    def text(value: str) -> dict[str, Any]:
        return lit("string", value)

    def positive(name: str) -> dict[str, Any]:
        return call("gt", ref(name), lit("integer", 0))

    derived = [
        ("counted", each("filter", ref("rows"), "row", in_force("row"))),
        ("measured", each("map", ref("counted"), "row", mover("row"))),
        (
            "moving",
            each(
                "filter",
                ref("measured"),
                "mover",
                call("ne", get("mover", "abs_change"), lit("integer", 0)),
            ),
        ),
        ("ranked", each("map", ref("moving"), "mover", with_rank("mover"))),
        ("top", ranked("le")),
        ("rest", ranked("gt")),
        ("top_change", total("top")),
        ("rest_change", total("rest")),
        (
            "unattributed",
            call(
                "sub",
                ref("group_total_change"),
                call("add", ref("top_change"), ref("rest_change")),
            ),
        ),
        ("withheld_now", each("filter", ref("withheld"), "item", in_force("item"))),
        ("missing_count", of_status("missing")),
        ("masked_count", of_status("masked")),
    ]
    unchanged = each(
        "filter",
        ref("measured"),
        "mover",
        call("eq", get("mover", "abs_change"), lit("integer", 0)),
    )
    outputs = {
        "top_movers": ref("top"),
        "totals": filled(
            "totals_shape",
            [
                ("top_ten_change", ref("top_change")),
                ("remainder_count", count(ref("rest"))),
                ("remainder_change", ref("rest_change")),
                ("unattributed_change", ref("unattributed")),
                ("unchanged_count", count(unchanged)),
            ],
        ),
        "withheld_values": ref("withheld_now"),
        "benchmark_check": call(
            "if",
            call("is_null", ref("benchmark_total_change")),
            text("not_published"),
            call(
                "if",
                call("eq", ref("benchmark_total_change"), ref("group_total_change")),
                text("matches"),
                text("differs"),
            ),
        ),
        "reconciliation": call(
            "if",
            call("eq", ref("unattributed"), lit("integer", 0)),
            text("balanced"),
            call(
                "if",
                call(
                    "gt", call("add", ref("missing_count"), ref("masked_count")), lit("integer", 0)
                ),
                text("withheld_values"),
                text("unexplained"),
            ),
        ),
        "withheld_check": call(
            "if",
            positive("missing_count"),
            call("if", positive("masked_count"), text("missing_and_masked"), text("missing")),
            call("if", positive("masked_count"), text("masked"), text("none")),
        ),
    }
    # One plain choice rather than a decision table: the table analyzer cannot reason about
    # lists, and a version whose analysis is inconclusive cannot be installed unattended.
    ready = call(
        "and",
        call("not", call("is_null", ref("benchmark_total_change"))),
        call("eq", ref("benchmark_total_change"), ref("group_total_change")),
        call("eq", ref("unattributed"), lit("integer", 0)),
        call("eq", call("add", ref("missing_count"), ref("masked_count")), lit("integer", 0)),
    )
    outputs["route"] = call("if", ready, text("ready_to_issue"), text("check_findings"))
    withheld_item = _schema(WITHHELD)["items"]
    definition = {
        "id": RULE_ID,
        "label": "Rank the all-other movers",
        "description": (
            "Rank the products in the all-other group on the report date by absolute volume "
            "change, ties by product key. Keep the top ten, total the rest against the "
            "group's total, list missing and masked values, and check the benchmark."
        ),
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [
            {"name": "report_date", "type": "string", "format": "date"},
            _schema(ROW),
            _schema(WITHHELD),
            {"name": "group_total_change", "type": "integer"},
            {"name": "benchmark_total_change", "type": "integer", "nullable": True},
        ],
        "output_fields": [
            {
                "name": "top_movers",
                "type": "array",
                "max_items": TOP,
                "items": {"type": "object", "properties": _fields(_MOVER_FIELDS)},
            },
            {
                "name": "totals",
                "type": "object",
                "properties": _fields(tuple((name, "integer") for name in _TOTAL_FIELDS)),
            },
            {"name": "withheld_values", "type": "array", "max_items": 20, "items": withheld_item},
            _enum("benchmark_check", BENCHMARK_CHECKS),
            _enum("reconciliation", RECONCILIATIONS),
            _enum("withheld_check", WITHHELD_CHECKS),
            _enum("route", ROUTES),
        ],
        "constraints": {},
        "references": {
            "mover_shape": {
                "version": 1,
                "key": "rank",
                "fields": _fields(_MOVER_FIELDS),
                "rows": [{name: "" if kind == "string" else 0 for name, kind in _MOVER_FIELDS}],
            },
            "totals_shape": {
                "version": 1,
                "key": "remainder_count",
                "fields": _fields(tuple((name, "integer") for name in _TOTAL_FIELDS)),
                "rows": [dict.fromkeys(_TOTAL_FIELDS, 0)],
            },
        },
        "derived": [
            {"id": f"derived-{name}", "name": name, "expr": expr} for name, expr in derived
        ],
        "table": None,
        "outputs": outputs,
        "cases": _cases(),
    }
    return FrozenLogic(
        id=RULE_ID, version=1, digest=definition_digest(definition), definition=definition
    )


# --- The rule's own cases, small enough to check by hand --------------------------------


def _row(key: str, prior: int, current: int, **mapping: str) -> dict[str, Any]:
    return {
        "product_key": key,
        "product_name": f"Synthetic line {key[3:]}",
        "group": mapping.get("group", ALL_OTHER),
        "mapped_from": mapping.get("mapped_from", "2026-01-01"),
        "mapped_until": mapping.get("mapped_until", OPEN_END),
        "prior_volume": prior,
        "current_volume": current,
    }


def _held(key: str, status: str) -> dict[str, Any]:
    row = _row(key, 0, 0)
    del row["prior_volume"], row["current_volume"]
    return {**row, "status": status}


def _mover(rank: int, key: str, prior: int, current: int) -> dict[str, Any]:
    return {
        "rank": rank,
        "product_key": key,
        "product_name": f"Synthetic line {key[3:]}",
        "prior_volume": prior,
        "current_volume": current,
        "volume_change": current - prior,
        "abs_change": abs(current - prior),
    }


def _case(
    case_id: str,
    report_date: str,
    rows: list[dict[str, Any]],
    total: int,
    benchmark: int | None,
    *,
    top: list[dict[str, Any]],
    totals: tuple[int, int, int, int, int],
    checks: tuple[str, str, str, str],
    withheld: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    held = withheld or []
    benchmark_check, reconciliation, withheld_check, route = checks
    return {
        "id": case_id,
        "inputs": {
            "report_date": report_date,
            "rows": rows,
            "withheld": held,
            "group_total_change": total,
            "benchmark_total_change": benchmark,
        },
        "expect": {
            "kind": "output",
            "outputs": {
                "top_movers": top,
                "totals": dict(zip(_TOTAL_FIELDS, totals, strict=True)),
                "withheld_values": [item for item in held if item["group"] == ALL_OTHER],
                "benchmark_check": benchmark_check,
                "reconciliation": reconciliation,
                "withheld_check": withheld_check,
                "route": route,
            },
        },
    }


def _cases() -> list[dict[str, Any]]:
    clean = ("matches", "balanced", "none", "ready_to_issue")
    return [
        # Equal sizes of opposite sign are ranked by product key. The list keeps the
        # source's order and each entry carries its rank.
        _case(
            "tie-on-sign",
            "2026-03-02",
            [_row("AO-102", 100, 70), _row("AO-101", 100, 130), _row("AO-103", 100, 110)],
            10,
            10,
            top=[
                _mover(2, "AO-102", 100, 70),
                _mover(1, "AO-101", 100, 130),
                _mover(3, "AO-103", 100, 110),
            ],
            totals=(10, 0, 0, 0, 0),
            checks=clean,
        ),
        # A record ending on the report date, a record to another group and a record
        # starting the day after are not in force. A record starting that day is.
        _case(
            "mapping-boundary",
            "2026-03-04",
            [
                _row("AO-104", 100, 150, mapped_until="2026-03-04"),
                _row("AO-104", 100, 150, group="core", mapped_from="2026-03-04"),
                _row("AO-115", 100, 80, mapped_from="2026-03-04"),
                _row("AO-116", 100, 190, mapped_from="2026-03-05"),
            ],
            -20,
            -20,
            top=[_mover(1, "AO-115", 100, 80)],
            totals=(-20, 0, 0, 0, 0),
            checks=clean,
        ),
        _case(
            "benchmark-missing",
            "2026-03-09",
            [_row("AO-101", 100, 105)],
            5,
            None,
            top=[_mover(1, "AO-101", 100, 105)],
            totals=(5, 0, 0, 0, 0),
            checks=("not_published", "balanced", "none", "check_findings"),
        ),
        # An unchanged product is counted, not ranked. A masked figure is listed, and the
        # part of the total that no row shows is unattributed.
        _case(
            "masked-only",
            "2026-03-05",
            [_row("AO-101", 100, 100)],
            15,
            15,
            withheld=[_held("AO-102", "masked")],
            top=[],
            totals=(0, 0, 0, 15, 1),
            checks=("matches", "withheld_values", "masked", "check_findings"),
        ),
    ]
