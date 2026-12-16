"""A certified FP&A review of the largest movers in the "all other" group, on synthetic data.

The type is specified in docs/sales-movers-review/SPECIFICATION.md (DA-07). It reads two
figures through the sales-data source adapter, ranks the movers with one approved rule, and
asks an FP&A reviewer to approve before the result is issued. It uses no model.
"""

from datetime import date
from typing import Literal

from workflow_studio_sdk.certified_types import CertifiedType, TypeRole
from workflow_studio_sdk.contracts import (
    Binding,
    Edge,
    FieldSpec,
    Node,
    Position,
    ReviewPolicy,
    Scalar,
    Workflow,
)
from workflow_studio_sdk.logic_contract import LogicPin

from ..sales_movers import answer_key, corpus, rule, source
from ..type_packs import Choice, ExampleCase, FormField, ObservedField, TypePack

TYPE_ID = "sales-movers-review"
DESCRIPTION = (
    "Rank the ten largest movers in the all-other group on a report date, total the rest "
    "against the group, and check the published benchmark. An FP&A reviewer approves before "
    "the result is issued. Synthetic stand-in data; no sales platform or model is used."
)
_SAVE_LABEL = "Issue the reviewed movers"
_DATES: list[Scalar] = list(corpus.REPORT_DATES)
_DEFAULT_DATE = corpus.REPORT_DATES[0]
RULE = rule.ranking_rule()
MOVERS, BENCHMARK = source.MOVERS, source.BENCHMARK


def _fields() -> dict[str, Binding]:
    """What the reviewer sees and the saved result holds: the request, the source figures
    the checks compare, and every output of the rule."""
    return {
        "report_date": Binding(source="input", field="report_date"),
        "compared_with": Binding(source="movers", field="compared_with"),
        "group_total_change": Binding(source="movers", field="group_total_change"),
        "benchmark_total_change": Binding(source="benchmark", field="published_total_change"),
        **{
            field["name"]: Binding(source="rank", field=field["name"])
            for field in RULE.definition["output_fields"]
        },
    }


def _workflow() -> Workflow:
    reviewed = _fields()
    nodes = [
        Node(
            id="movers",
            kind="operation",
            label=MOVERS.label,
            operation=MOVERS.id,
            bindings={"report_date": reviewed["report_date"]},
            position=Position(x=60, y=150),
        ),
        Node(
            id="benchmark",
            kind="operation",
            label=BENCHMARK.label,
            operation=BENCHMARK.id,
            bindings={"report_date": reviewed["report_date"]},
            position=Position(x=350, y=150),
        ),
        Node(
            id="rank",
            kind="logic",
            label="Rank the movers",
            logic=LogicPin(id=RULE.id, version=RULE.version, digest=RULE.digest),
            bindings={
                "report_date": reviewed["report_date"],
                "rows": Binding(source="movers", field="rows"),
                "withheld": Binding(source="movers", field="withheld"),
                "group_total_change": reviewed["group_total_change"],
                "benchmark_total_change": reviewed["benchmark_total_change"],
            },
            position=Position(x=640, y=150),
        ),
        Node(
            id="review",
            kind="review",
            label="Review the ranked movers",
            bindings=reviewed,
            review=ReviewPolicy(),
            position=Position(x=930, y=150),
        ),
        Node(
            id="save",
            kind="publish",
            label=_SAVE_LABEL,
            bindings=reviewed,
            position=Position(x=1220, y=150),
        ),
    ]
    edges = [
        Edge(source=node.id, target=following.id)
        for node, following in zip(nodes[:-1], nodes[1:], strict=True)
    ]
    edges[-1] = Edge(source="review", target="save", port="approved")
    return Workflow(
        schema_version=4,
        id=TYPE_ID,
        name="Sales movers review",
        description=DESCRIPTION,
        inputs=[FieldSpec(name="report_date", format="date", enum=_DATES)],
        example_input={"report_date": _DEFAULT_DATE},
        nodes=nodes,
        edges=edges,
        logic_definitions={RULE.digest: RULE},
    )


DESCRIPTOR = CertifiedType(
    id=TYPE_ID,
    version=1,
    label="Sales movers review",
    noun="sales movers review",
    description=DESCRIPTION,
    code_prefix="movers",
    roles=(
        TypeRole(
            role="movers",
            node="movers",
            label=MOVERS.label,
            detail=(
                "Read each product's volumes and mapping records for the report date, the "
                "missing and masked figures, and the group's total."
            ),
            kind="operation",
            operation=MOVERS.id,
            connect="Connect the movers read to the benchmark read.",
            draft_use="query the sales data",
        ),
        TypeRole(
            role="benchmark",
            node="benchmark",
            label=BENCHMARK.label,
            detail="Read the published total change for the group, if one has been published.",
            kind="operation",
            operation=BENCHMARK.id,
            connect="Connect the benchmark read to the ranking rule.",
            draft_use="query the benchmark",
        ),
        TypeRole(
            role="rank",
            node="rank",
            label="Rank the movers",
            detail=(
                "Rank by absolute change with ties by product key, keep ten, total the rest, "
                "list withheld values, check the benchmark and recommend a route."
            ),
            kind="logic",
            logic_id=rule.RULE_ID,
            connect="Connect the rule to the review.",
            draft_use="set the recommended route",
        ),
        TypeRole(
            role="review",
            node="review",
            label="Review the ranked movers",
            detail=(
                "An FP&A reviewer checks the ranking and the findings, and can choose a "
                "different outcome from the recommended route."
            ),
            kind="review",
            connect="Connect approval to the issued result.",
            draft_use="be added to the fields under review",
        ),
        TypeRole(
            role="save",
            node="save",
            label=_SAVE_LABEL,
            detail="Save the ranked list, the remainder and the findings if the reviewer approves.",
            kind="publish",
            connect="Connect this block only to the reviewer's approval.",
            draft_use="be saved in the result",
        ),
    ),
    variants=(_workflow(),),
)


def _label(report_date: str) -> str:
    day = date.fromisoformat(report_date)
    return f"{day:%a} {day.day} {day:%B %Y}"


READY = ("ready_to_issue", "matches", "balanced", "none")


def _case(
    name: str,
    report_date: str,
    expected: tuple[str, str, str, str],
    action: Literal["approve", "reject"] = "approve",
) -> ExampleCase:
    """A request for one synthetic date, with the route and the three checks it must give
    (route, benchmark check, reconciliation, withheld values), as section 6 of the
    specification works them out."""
    return ExampleCase(
        name=name,
        form={"report_date": report_date},
        action=action,
        expected_outcome="approved" if action == "approve" else "returned",
        expected=dict(
            zip(
                ("route", "benchmark_check", "reconciliation", "withheld_check"),
                expected,
                strict=True,
            )
        ),
    )


def _choices(values: tuple[str, ...], labels: dict[str, str]) -> list[Choice]:
    return [Choice(value=value, label=labels[value]) for value in values]


# Four of the eight dates: a tie, a mapping change, withheld values and a benchmark that
# differs. Every example case runs in one request while the analyst waits, so the set is
# kept to what the gate needs. All eight dates stay on the request form, and the API journey
# test runs each as a real request held to the answer key.
PACK = TypePack(
    descriptor=DESCRIPTOR,
    operations=(MOVERS, BENCHMARK),
    rules=(RULE,),
    cases=(
        _case("ties-by-product-key", "2026-03-03", READY),
        _case("mapping-on-report-date", "2026-03-04", READY),
        _case(
            "withheld-values-accepted",
            "2026-03-05",
            ("check_findings", "matches", "withheld_values", "missing_and_masked"),
        ),
        _case(
            "benchmark-differs",
            "2026-03-06",
            ("check_findings", "differs", "balanced", "none"),
            "reject",
        ),
    ),
    form=(
        FormField(
            name="report_date",
            label="Report date (synthetic data)",
            kind="choice",
            default=_DEFAULT_DATE,
            choices=[Choice(value=day, label=_label(day)) for day in corpus.REPORT_DATES],
        ),
    ),
    observed=(
        ObservedField(
            name="route",
            label="Recommended route",
            path=["route"],
            choices=_choices(
                rule.ROUTES,
                {"ready_to_issue": "Ready to issue", "check_findings": "Check the findings"},
            ),
        ),
        ObservedField(
            name="benchmark_check",
            label="Benchmark check",
            path=["benchmark_check"],
            choices=_choices(
                rule.BENCHMARK_CHECKS,
                {
                    "matches": "Matches the benchmark",
                    "differs": "Differs from the benchmark",
                    "not_published": "No benchmark published",
                },
            ),
        ),
        ObservedField(
            name="reconciliation",
            label="Reconciliation to the group total",
            path=["reconciliation"],
            choices=_choices(
                rule.RECONCILIATIONS,
                {
                    "balanced": "Balanced",
                    "withheld_values": "Explained by withheld values",
                    "unexplained": "Unexplained difference",
                },
            ),
        ),
        ObservedField(
            name="withheld_check",
            label="Withheld values",
            path=["withheld_check"],
            choices=_choices(
                rule.WITHHELD_CHECKS,
                {
                    "none": "None withheld",
                    "missing": "Missing values",
                    "masked": "Masked values",
                    "missing_and_masked": "Missing and masked values",
                },
            ),
        ),
    ),
    build_input=lambda form, now: {"report_date": form["report_date"]},
    expected_outputs=lambda inputs: answer_key.rule_outputs(corpus.day(inputs["report_date"])),
    access_notes=(
        "Requesters choose a report date. Every figure comes from a synthetic stand-in.",
        "The rule ranks the movers and recommends a route. No model is used.",
        "An FP&A reviewer needs review permission and must be someone other than the requester.",
    ),
)
