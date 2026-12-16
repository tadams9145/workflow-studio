"""The packaged, synthetic pricing-review blueprint and its source examples."""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import Field
from workflow_studio_sdk.certified_authoring import PricingCase as PricingCase
from workflow_studio_sdk.contracts import Wire
from workflow_studio_sdk.finance_models import SourceDossier

from . import finance_domain, fixtures
from .contracts import Binding, Edge, Node, Operation, Position, Workflow

WORKFLOW_ID = "finance-acr-demo-v1"
MODEL_OPERATION = "model.summary.v1"


class PricingCases(Wire):
    revision: Annotated[int, Field(ge=1)]
    cases: Annotated[list[PricingCase], Field(min_length=3, max_length=12)]


class RequestExample(Wire):
    requested: Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,17})\.[0-9]{1,6}$")] = "120.00"
    opa_status: Literal["none", "in_flight"] = "none"


class PricingInput(Wire):
    generation: Literal[1]
    dossier: SourceDossier


class PricingBlueprint(Wire):
    workflow: Workflow
    cases: list[PricingCase]


def operations(*, include_summary: bool = True) -> list[Operation]:
    parts = finance_domain.business_operations()
    if include_summary:
        parts.append(next(op for op in fixtures.operations() if op.id == MODEL_OPERATION))
    return parts


def workflow(*, include_summary: bool = True) -> Workflow:
    spec = finance_domain.business_workflow()
    spec.id = WORKFLOW_ID
    spec.name = "Pricing change review"
    spec.description = (
        "Evaluate a synthetic price request and send the findings for independent review."
    )
    if include_summary:
        summary = Node(
            id="summary",
            kind="operation",
            label="Draft a request summary",
            operation=MODEL_OPERATION,
            bindings={
                "description": Binding(source="input", field="dossier", path=["acr_id"]),
                "customer_name": Binding(source="input", field="dossier", path=["agreement_id"]),
            },
            position=Position(x=925, y=250),
        )
        review = next(node for node in spec.nodes if node.kind == "review")
        save = next(node for node in spec.nodes if node.kind == "publish")
        review.position = Position(x=1210, y=250)
        save.position = Position(x=1495, y=250)
        spec.nodes.insert(spec.nodes.index(review), summary)
        edge = next(edge for edge in spec.edges if edge.target == review.id)
        edge.target = summary.id
        spec.edges.append(Edge(source=summary.id, target=review.id))
    return spec


def fresh_input(
    now: str | None = None,
    *,
    acr_id: str | None = None,
    requested: str = "120.00",
    opa_status: Literal["none", "in_flight"] = "none",
) -> dict[str, Any]:
    """Generate both the request and its matching cited source at submission time."""
    dossier = finance_domain.example_dossier(now or datetime.now(UTC).isoformat())
    dossier["acr_id"] = acr_id or f"ACR-{uuid4().int % 10**24:024d}"
    dossier["opa_status"] = opa_status
    change = dossier["changes"][0]
    change["requested"] = requested
    dossier["documents"][0]["text"] = "\n".join(
        (
            finance_domain._document_header(finance_domain._dossier_payload(dossier)),
            "|".join(finance_domain._change_tokens(change)),
        )
    )
    return {"generation": 1, "dossier": dossier}


def refresh_test_input(inputs: dict[str, Any], now: str) -> dict[str, Any]:
    """Recapture a synthetic example at rehearsal time, preserving its cited change lines."""
    updated = deepcopy(inputs)
    dossier = updated["dossier"]
    old_header = finance_domain._document_header(dossier)
    dossier["source_as_of"] = now
    new_header = finance_domain._document_header(dossier)
    for document in dossier["documents"]:
        header, newline, detail = document["text"].partition("\n")
        if header == old_header:
            document["text"] = new_header + newline + detail
    return updated


def example_cases() -> list[PricingCase]:
    source_time = finance_domain.example_dossier()["source_as_of"]
    return [
        PricingCase(
            name="above-reference",
            inputs=fresh_input(source_time, acr_id="ACR-6101"),
            action="approve",
            expected_route="route",
            expected_outcome="approved",
        ),
        PricingCase(
            name="below-reference",
            inputs=fresh_input(source_time, acr_id="ACR-6102", requested="105.00"),
            action="reject",
            expected_route="return",
            expected_outcome="returned",
        ),
        PricingCase(
            name="in-flight-opa",
            inputs=fresh_input(source_time, acr_id="ACR-6103", opa_status="in_flight"),
            action="reject",
            expected_route="return",
            expected_outcome="returned",
        ),
    ]
