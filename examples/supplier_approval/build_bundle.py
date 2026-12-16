"""Portable supplier approval. Imports only the distributed SDK, never Studio internals."""

import argparse
from pathlib import Path
from typing import Any

from workflow_studio_sdk import (
    Binding,
    ConnectorPack,
    Edge,
    FieldSpec,
    FixtureCase,
    Node,
    Operation,
    Position,
    ReviewPolicy,
    Scenario,
    ValueSchema,
    Workflow,
    WorkflowBundle,
)


def make_connector() -> ConnectorPack:
    profile = FieldSpec(
        name="profile",
        type="object",
        properties=[
            FieldSpec(name="supplier_id"),
            FieldSpec(name="name"),
            FieldSpec(name="region", enum=["north", "south"]),
            FieldSpec(name="renewal_date", format="date"),
            FieldSpec(name="credit_limit", format="decimal"),
            FieldSpec(name="tags", type="array", items=ValueSchema(), max_items=3),
            FieldSpec(name="contact", nullable=True, required=False),
        ],
    )
    north = {
        "profile": {
            "supplier_id": "SUP-01",
            "name": "Fictional Pine Supply",
            "region": "north",
            "renewal_date": "2027-03-01",
            "credit_limit": "1250.00",
            "tags": ["synthetic", "priority"],
            "contact": None,
        }
    }
    south = {
        "profile": {
            "supplier_id": "SUP-02",
            "name": "Fictional Cedar Supply",
            "region": "south",
            "renewal_date": "2027-04-01",
            "credit_limit": "50.00",
            "tags": ["synthetic"],
        }
    }
    lookup = Operation(
        schema_version=2,
        id="supplier.lookup.v1",
        label="Read supplier profile",
        description="Fictional procurement records. No source system is connected.",
        connection="synthetic-fixture",
        inputs=[FieldSpec(name="supplier_id")],
        outputs=[profile],
        example_input={"supplier_id": "SUP-01"},
        fixture_response=north,
        fixture_cases=[
            FixtureCase(inputs={"supplier_id": "SUP-01"}, response=north),
            FixtureCase(inputs={"supplier_id": "SUP-02"}, response=south),
            FixtureCase(inputs={"supplier_id": "SUP-STALE"}, error="stale_source"),
        ],
    )
    routing = Operation(
        schema_version=2,
        id="supplier.policy.v1",
        label="Read review policy",
        description="Synthetic regional routing policy. All packets still require review.",
        connection="synthetic-fixture",
        inputs=[FieldSpec(name="region", enum=["north", "south"])],
        outputs=[
            FieldSpec(name="standard", type="boolean"),
            FieldSpec(name="checklist", type="array", items=ValueSchema(), max_items=3),
        ],
        example_input={"region": "north"},
        fixture_response={"standard": True, "checklist": ["Confirm contract"]},
        fixture_cases=[
            FixtureCase(
                inputs={"region": "north"},
                response={"standard": True, "checklist": ["Confirm contract"]},
            ),
            FixtureCase(
                inputs={"region": "south"},
                response={"standard": False, "checklist": ["Review terms", "Confirm owner"]},
            ),
        ],
    )
    return ConnectorPack(id="procurement-fixtures", version="1.0.0", operations=[lookup, routing])


def inputs(supplier: str) -> dict[str, Any]:
    return {"supplier_id": supplier, "request": {"needed_by": "2027-02-01", "budget": "250.00"}}


def make_bundle() -> WorkflowBundle:
    """Reuse the exact existing supplier operations under a new v3 workflow ID."""

    def b(source: str, field: str, *path: str) -> Binding:
        return Binding(source=source, field=field, path=list(path))

    fields = {
        "supplier": b("lookup", "profile", "name"),
        "profile": b("lookup", "profile"),
        "checklist": b("policy", "checklist"),
        "standard_route": b("policy", "standard"),
        "budget": b("input", "request", "budget"),
        "needed_by": b("input", "request", "needed_by"),
    }
    workflow = Workflow(
        schema_version=3,
        id="supplier-approval",
        name="Supplier request with human approval",
        description="Fictional supplier request: inspect profile and regional checklist, then review the exact packet. No purchase or source write occurs.",
        inputs=[
            FieldSpec(name="supplier_id"),
            FieldSpec(
                name="request",
                type="object",
                properties=[
                    FieldSpec(name="needed_by", format="date"),
                    FieldSpec(name="budget", format="decimal"),
                ],
            ),
        ],
        example_input=inputs("SUP-01"),
        nodes=[
            Node(
                id="lookup",
                kind="operation",
                label="Read supplier profile",
                operation="supplier.lookup.v1",
                bindings={"supplier_id": b("input", "supplier_id")},
                position=Position(x=50.0, y=55.0),
            ),
            Node(
                id="policy",
                kind="operation",
                label="Read regional checklist",
                operation="supplier.policy.v1",
                bindings={"region": b("lookup", "profile", "region")},
                position=Position(x=365.0, y=55.0),
            ),
            Node(
                id="review",
                kind="review",
                label="Review supplier request",
                bindings=fields,
                review=ReviewPolicy(expires_after_seconds=3600, evidence_max_age_seconds=3600),
                position=Position(x=50.0, y=255.0),
            ),
            Node(
                id="save",
                kind="publish",
                label="Save approved request",
                bindings=fields,
                position=Position(x=365.0, y=255.0),
            ),
        ],
        edges=[
            Edge(source="lookup", target="policy"),
            Edge(source="policy", target="review"),
            Edge(source="review", port="approved", target="save"),
        ],
    )
    return WorkflowBundle.build(
        workflow,
        make_connector().operations,
        [
            Scenario(
                name="standard-request-awaits-review",
                inputs=inputs("SUP-01"),
                status="awaiting_review",
            ),
            Scenario(
                name="manual-request-awaits-review",
                inputs=inputs("SUP-02"),
                status="awaiting_review",
            ),
            Scenario(
                name="stale-source",
                inputs=inputs("SUP-STALE"),
                status="blocked",
                reason="stale_source",
            ),
            Scenario(
                name="unknown-source",
                inputs=inputs("SUP-UNKNOWN"),
                status="blocked",
                reason="fixture_unavailable",
            ),
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    make_bundle().write(args.output)
    print("Created a synthetic supplier-approval bundle.")
