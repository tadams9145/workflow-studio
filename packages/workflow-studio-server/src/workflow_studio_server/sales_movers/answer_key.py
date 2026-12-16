"""The answer key: what the sales movers review must say for each synthetic report date.

This is an oracle written straight from the specification (docs/sales-movers-review/
SPECIFICATION.md section 4) in plain Python. It shares no code with the rule or with the
stand-in source, so agreement between the three is evidence that each is right. Its own
answers on the corpus are pinned by hand in the tests.

`answer` reads the corpus itself: which products are in the group comes from the mapping
history. `from_reads` reads what a source returned, row by row, as the rule does. The two
must agree on every corpus date, which checks the stand-in source as well.
"""

from collections.abc import Mapping as Readonly
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .corpus import ALL_OTHER, MAPPINGS, Day, Mapping, prior_volume, product_name

TOP = 10
TOTALS = (
    "top_ten_change",
    "remainder_count",
    "remainder_change",
    "unattributed_change",
    "unchanged_count",
)
CHECKS = ("benchmark_check", "reconciliation", "withheld_check", "route")


def in_force(mapping: Mapping, report_date: str) -> bool:
    """A mapping is in force from its first day up to, but not including, its last day."""
    return mapping.mapped_from <= report_date < mapping.mapped_until


def in_group(key: str, report_date: str) -> bool:
    """Whether the product maps to the "all other" group on the report date."""
    return any(
        in_force(mapping, report_date) and mapping.group == ALL_OTHER for mapping in MAPPINGS[key]
    )


@dataclass(frozen=True)
class Figure:
    """One counted product's volumes."""

    product_key: str
    product_name: str
    prior_volume: int
    current_volume: int

    @property
    def change(self) -> int:
        return self.current_volume - self.prior_volume


def answer(day: Day) -> dict[str, Any]:
    """Every output of the review for one corpus day, in the answer key's flat shape."""
    date = day.report_date
    counted = [
        Figure(key, product_name(key), prior_volume(key), prior_volume(key) + change)
        for key, change in day.changes.items()
        if in_group(key, date)
    ]
    withheld = [(key, status) for key, status in day.withheld.items() if in_group(key, date)]
    return _conclude(counted, withheld, day.group_total_change, day.benchmark_total_change)


def rule_outputs(day: Day) -> dict[str, Any]:
    """Every output of the rule for a corpus day, in the shape and order the rule gives them
    from the stand-in source, which returns rows in product key order."""
    flat = answer(day)
    withheld = [
        {
            "product_key": key,
            "product_name": product_name(key),
            "group": mapping.group,
            "mapped_from": mapping.mapped_from,
            "mapped_until": mapping.mapped_until,
            "status": status,
        }
        for key, status in sorted(day.withheld.items())
        for mapping in MAPPINGS[key]
        if mapping.group == ALL_OTHER and in_force(mapping, day.report_date)
    ]
    return {
        "top_movers": sorted(flat["top_movers"], key=lambda mover: mover["product_key"]),
        "totals": {name: flat[name] for name in TOTALS},
        "withheld_values": withheld,
        **{name: flat[name] for name in CHECKS},
    }


def from_reads(
    report_date: str,
    rows: Sequence[Readonly[str, Any]],
    withheld: Sequence[Readonly[str, Any]],
    group_total_change: int,
    benchmark_total_change: int | None,
) -> dict[str, Any]:
    """Every output of the review for what a source returned, in the flat shape."""

    def counts(row: Readonly[str, Any]) -> bool:
        record = Mapping(row["group"], row["mapped_from"], row["mapped_until"])
        return record.group == ALL_OTHER and in_force(record, report_date)

    counted = [
        Figure(row["product_key"], row["product_name"], row["prior_volume"], row["current_volume"])
        for row in rows
        if counts(row)
    ]
    held = [(row["product_key"], row["status"]) for row in withheld if counts(row)]
    return _conclude(counted, held, group_total_change, benchmark_total_change)


def _conclude(
    counted: Sequence[Figure],
    withheld: Sequence[tuple[str, str]],
    group_total: int,
    benchmark_total: int | None,
) -> dict[str, Any]:
    moving = sorted(
        (item for item in counted if item.change != 0),
        key=lambda item: (-abs(item.change), item.product_key),
    )
    top, rest = moving[:TOP], moving[TOP:]
    top_change = sum(item.change for item in top)
    rest_change = sum(item.change for item in rest)
    unattributed = group_total - top_change - rest_change
    missing = sorted(key for key, status in withheld if status == "missing")
    masked = sorted(key for key, status in withheld if status == "masked")

    if benchmark_total is None:
        benchmark = "not_published"
    elif benchmark_total == group_total:
        benchmark = "matches"
    else:
        benchmark = "differs"
    if unattributed == 0:
        reconciliation = "balanced"
    elif withheld:
        reconciliation = "withheld_values"
    else:
        reconciliation = "unexplained"
    withheld_check = {
        (False, False): "none",
        (True, False): "missing",
        (False, True): "masked",
        (True, True): "missing_and_masked",
    }[(bool(missing), bool(masked))]
    clean = benchmark == "matches" and reconciliation == "balanced" and withheld_check == "none"
    return {
        "top_movers": [
            {
                "rank": rank,
                "product_key": item.product_key,
                "product_name": item.product_name,
                "prior_volume": item.prior_volume,
                "current_volume": item.current_volume,
                "volume_change": item.change,
                "abs_change": abs(item.change),
            }
            for rank, item in enumerate(top, start=1)
        ],
        "top_ten_change": top_change,
        "remainder_count": len(rest),
        "remainder_change": rest_change,
        "unattributed_change": unattributed,
        "unchanged_count": sum(1 for item in counted if item.change == 0),
        "missing_values": missing,
        "masked_values": masked,
        "benchmark_check": benchmark,
        "reconciliation": reconciliation,
        "withheld_check": withheld_check,
        "route": "ready_to_issue" if clean else "check_findings",
    }
