"""Procurement team's example. Imports only the distributed SDK, never Studio internals."""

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


def make_bundle() -> WorkflowBundle:
    def b(source: str, field: str, *path: str) -> Binding:
        return Binding(source=source, field=field, path=list(path))

    inputs = [
        FieldSpec(name="supplier_id"),
        FieldSpec(
            name="request",
            type="object",
            properties=[
                FieldSpec(name="needed_by", format="date"),
                FieldSpec(name="budget", format="decimal"),
                FieldSpec(name="note", required=False, nullable=True),
            ],
        ),
    ]

    def case(supplier: str) -> dict[str, Any]:
        return {"supplier_id": supplier, "request": {"needed_by": "2027-02-01", "budget": "250.00"}}

    common = {
        "supplier": b("lookup", "profile", "name"),
        "profile": b("lookup", "profile"),
        "checklist": b("policy", "checklist"),
        "budget": b("input", "request", "budget"),
    }
    workflow = Workflow(
        schema_version=2,
        id="supplier-review",
        name="Supplier review packet",
        description="Procurement's reusable synthetic workflow. Nested contracts, two routes and a blocked source.",
        inputs=inputs,
        example_input=case("SUP-01"),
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
                label="Read review policy",
                operation="supplier.policy.v1",
                bindings={"region": b("lookup", "profile", "region")},
                position=Position(x=365.0, y=55.0),
            ),
            Node(
                id="route",
                kind="condition",
                label="Standard review route?",
                bindings={"value": b("policy", "standard")},
                equals=True,
                position=Position(x=365.0, y=255.0),
            ),
            Node(
                id="standard",
                kind="publish",
                label="Save standard review packet",
                bindings=common,
                position=Position(x=50.0, y=455.0),
            ),
            Node(
                id="manual",
                kind="publish",
                label="Save manual review packet",
                bindings=common,
                position=Position(x=365.0, y=455.0),
            ),
        ],
        edges=[
            Edge(source="lookup", target="policy", port="next"),
            Edge(source="policy", target="route", port="next"),
            Edge(source="route", target="standard", port="yes"),
            Edge(source="route", target="manual", port="no"),
        ],
    )
    tests = [
        Scenario(
            name="standard-route",
            inputs=case("SUP-01"),
            status="completed",
            expected_fields={
                "supplier": "Fictional Pine Supply",
                "budget": "250.00",
                "checklist": ["Confirm contract"],
            },
        ),
        Scenario(
            name="manual-route",
            inputs=case("SUP-02"),
            status="completed",
            expected_fields={
                "supplier": "Fictional Cedar Supply",
                "checklist": ["Review terms", "Confirm owner"],
            },
        ),
        Scenario(
            name="stale-source", inputs=case("SUP-STALE"), status="blocked", reason="stale_source"
        ),
        Scenario(
            name="unknown-source",
            inputs=case("SUP-UNKNOWN"),
            status="blocked",
            reason="fixture_unavailable",
        ),
    ]
    return WorkflowBundle.build(workflow, make_connector().operations, tests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    make_bundle().write(args.output)
    print("Created a synthetic supplier-review bundle.")
