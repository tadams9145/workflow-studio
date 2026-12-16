"""The sales-data source adapter for the sales movers review, with a stand-in behind it.

The adapter is the two read operations, `sales-movers.movers.v1` and
`sales-movers.benchmark.v1`, and their contract (docs/sales-movers-review/SPECIFICATION.md
section 3). The stand-in answers both reads from the synthetic corpus. Its answers are the
operations' approved synthetic cases, on the `synthetic-fixture` connection, so a workflow
reads it exactly as it will read a live adapter. There is no write operation.

When the broker and the source-adapter contract exist (lanes 7D and 9A), a live adapter
implements `SalesDataSource` behind the same two operations (DA-08). Until then nothing
here reaches a sales data platform.
"""

from typing import Any, Final, Literal, Protocol

from workflow_studio_sdk.contracts import (
    FieldSpec,
    FixtureCase,
    Operation,
    Scalar,
    ValueSchema,
    check_payload,
)

from .corpus import MAPPINGS, REPORT_DATES, day, prior_volume, product_name

MAX_ROWS = 20
CONNECTION: Final[Literal["synthetic-fixture"]] = "synthetic-fixture"
BENCHMARK_NAME = "Synthetic daily sales benchmark"
_DATES: list[Scalar] = list(REPORT_DATES)


def _mapping_fields() -> list[FieldSpec]:
    return [
        FieldSpec(name="product_key"),
        FieldSpec(name="product_name"),
        FieldSpec(name="group"),
        FieldSpec(name="mapped_from", format="date"),
        FieldSpec(name="mapped_until", format="date"),
    ]


ROW = FieldSpec(
    name="rows",
    type="array",
    max_items=MAX_ROWS,
    items=ValueSchema(
        type="object",
        properties=[
            *_mapping_fields(),
            FieldSpec(name="prior_volume", type="integer"),
            FieldSpec(name="current_volume", type="integer"),
        ],
    ),
)
WITHHELD = FieldSpec(
    name="withheld",
    type="array",
    max_items=MAX_ROWS,
    items=ValueSchema(
        type="object",
        properties=[*_mapping_fields(), FieldSpec(name="status", enum=["missing", "masked"])],
    ),
)
MOVERS_OUTPUTS = [
    FieldSpec(name="compared_with", format="date"),
    ROW,
    WITHHELD,
    FieldSpec(name="group_total_change", type="integer"),
]
BENCHMARK_OUTPUTS = [
    FieldSpec(name="benchmark_name"),
    FieldSpec(name="published_total_change", type="integer", nullable=True),
]


class Unavailable(LookupError):
    """The source holds nothing for this report date. No result is published."""


class SalesDataSource(Protocol):
    """The two reads. Each returns a document that fits its operation's outputs."""

    def movers(self, report_date: str) -> dict[str, Any]: ...

    def benchmark(self, report_date: str) -> dict[str, Any]: ...


def check_movers(answer: dict[str, Any]) -> None:
    """Refuse a movers answer that breaks the read contract, with ValueError.

    Beyond its schema: each product's mapping records follow one another and never overlap,
    a withheld product has no figure, and no volume is negative.
    """
    check_payload(MOVERS_OUTPUTS, answer)
    seen: dict[str, list[tuple[str, str]]] = {}
    for row in [*answer["rows"], *answer["withheld"]]:
        if row["mapped_from"] >= row["mapped_until"]:
            raise ValueError("A mapping record must end after it starts.")
        seen.setdefault(row["product_key"], []).append((row["mapped_from"], row["mapped_until"]))
    for records in seen.values():
        ordered = sorted(set(records))
        if len(ordered) != len(records) or any(
            earlier[1] > later[0] for earlier, later in zip(ordered, ordered[1:], strict=False)
        ):
            raise ValueError("A product's mapping records overlap.")
    figures = {row["product_key"] for row in answer["rows"]}
    if figures & {row["product_key"] for row in answer["withheld"]}:
        raise ValueError("A withheld product cannot also have a figure.")
    if any(row["prior_volume"] < 0 or row["current_volume"] < 0 for row in answer["rows"]):
        raise ValueError("A volume cannot be negative.")


class StandInSalesSource:
    """Answers both reads from the synthetic corpus. Nothing is fetched from anywhere."""

    def movers(self, report_date: str) -> dict[str, Any]:
        try:
            item = day(report_date)
        except KeyError:
            raise Unavailable(report_date) from None

        def records(key: str) -> list[dict[str, Any]]:
            return [
                {
                    "product_key": key,
                    "product_name": product_name(key),
                    "group": mapping.group,
                    "mapped_from": mapping.mapped_from,
                    "mapped_until": mapping.mapped_until,
                }
                for mapping in MAPPINGS[key]
            ]

        rows = [
            {
                **record,
                "prior_volume": prior_volume(key),
                "current_volume": prior_volume(key) + change,
            }
            for key, change in sorted(item.changes.items())
            for record in records(key)
        ]
        withheld = [
            {**record, "status": status}
            for key, status in sorted(item.withheld.items())
            for record in records(key)
        ]
        answer = {
            "compared_with": item.compared_with,
            "rows": rows,
            "withheld": withheld,
            "group_total_change": item.group_total_change,
        }
        check_movers(answer)
        return answer

    def benchmark(self, report_date: str) -> dict[str, Any]:
        try:
            item = day(report_date)
        except KeyError:
            raise Unavailable(report_date) from None
        answer = {
            "benchmark_name": BENCHMARK_NAME,
            "published_total_change": item.benchmark_total_change,
        }
        check_payload(BENCHMARK_OUTPUTS, answer)
        return answer


STAND_IN = StandInSalesSource()


def _cases(read: str) -> list[FixtureCase]:
    answer = getattr(STAND_IN, read)
    return [
        FixtureCase(inputs={"report_date": date}, response=answer(date)) for date in REPORT_DATES
    ]


def _operation(read: str, **contract: Any) -> Operation:
    cases = _cases(read)
    assert cases[0].response is not None
    return Operation(
        schema_version=2,
        connection=CONNECTION,
        inputs=[FieldSpec(name="report_date", format="date", enum=_DATES)],
        example_input=cases[0].inputs,
        fixture_response=cases[0].response,
        fixture_cases=cases,
        **contract,
    )


MOVERS = _operation(
    "movers",
    id="sales-movers.movers.v1",
    label="Read the all-other movers",
    description=(
        "Read each product's volumes for the report date and the compared day, with its "
        "mapping records, the products whose figures are missing or masked, and the "
        "group's total. Synthetic stand-in data; no sales platform is read."
    ),
    outputs=MOVERS_OUTPUTS,
)
BENCHMARK = _operation(
    "benchmark",
    id="sales-movers.benchmark.v1",
    label="Read the published benchmark",
    description=(
        "Read the published total change for the all-other group on the report date, or "
        "nothing if none is published. Synthetic stand-in data; nothing is published."
    ),
    outputs=BENCHMARK_OUTPUTS,
)


def rule_inputs(report_date: str, source: SalesDataSource = STAND_IN) -> dict[str, Any]:
    """The rule's inputs for a report date, bound from the two reads as a workflow binds them."""
    movers, benchmark = source.movers(report_date), source.benchmark(report_date)
    return {
        "report_date": report_date,
        "rows": movers["rows"],
        "withheld": movers["withheld"],
        "group_total_change": movers["group_total_change"],
        "benchmark_total_change": benchmark["published_total_change"],
    }
