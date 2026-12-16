"""Fictional inputs and local response doubles; nothing here opens a connection."""

from .contracts import Operation, Workflow


def operations() -> list[Operation]:
    return [
        Operation.model_validate(x)
        for x in [
            {
                "id": "case.lookup.v1",
                "label": "Read service case",
                "description": "Look up a fictional service case. CASE-1042 is urgent; CASE-1043 is routine; CASE-STALE is blocked.",
                "connection": "azure-function-fixture",
                "inputs": [{"name": "case_id", "type": "string"}],
                "outputs": [
                    {"name": k, "type": "string"}
                    for k in ["case_id", "customer_id", "priority", "description"]
                ],
                "example_input": {"case_id": "CASE-1042"},
                "fixture_response": {
                    "case_id": "CASE-1042",
                    "customer_id": "CUST-208",
                    "priority": "high",
                    "description": "Fictional rinse station needs a service visit.",
                },
            },
            {
                "id": "customer.lookup.v1",
                "label": "Read customer context",
                "description": "Read a synthetic customer record through the Snowflake adapter contract.",
                "connection": "snowflake-fixture",
                "inputs": [{"name": "customer_id", "type": "string"}],
                "outputs": [
                    {"name": k, "type": "string"}
                    for k in ["customer_name", "region", "service_tier"]
                ],
                "example_input": {"customer_id": "CUST-208"},
                "fixture_response": {
                    "customer_name": "Northstar Kitchens (fictional)",
                    "region": "Midwest",
                    "service_tier": "Priority care",
                },
            },
            {
                "id": "model.summary.v1",
                "label": "Draft service brief",
                "description": "A deterministic response double. Demonstrates an AI contract; no model is called.",
                "connection": "scripted-model",
                "inputs": [{"name": k, "type": "string"} for k in ["description", "customer_name"]],
                "outputs": [{"name": "summary", "type": "string"}],
                "example_input": {
                    "description": "Fictional service request.",
                    "customer_name": "Northstar Kitchens (fictional)",
                },
                "fixture_response": {
                    "summary": "Synthetic draft. Review the service request before taking action."
                },
            },
        ]
    ]


def template() -> Workflow:
    def b(source: str, field: str) -> dict[str, str]:
        return {"source": source, "field": field}

    return Workflow.model_validate(
        {
            "id": "service-brief",
            "name": "Service response brief",
            "description": "Turn a service case into a reviewable brief using two synthetic services and a scripted AI step.",
            "inputs": [{"name": "case_id", "type": "string"}],
            "example_input": {"case_id": "CASE-1042"},
            "nodes": [
                {
                    "id": "case",
                    "kind": "operation",
                    "label": "Read service case",
                    "operation": "case.lookup.v1",
                    "bindings": {"case_id": b("input", "case_id")},
                    "position": {"x": 50.0, "y": 55.0},
                },
                {
                    "id": "customer",
                    "kind": "operation",
                    "label": "Read customer context",
                    "operation": "customer.lookup.v1",
                    "bindings": {"customer_id": b("case", "customer_id")},
                    "position": {"x": 365.0, "y": 55.0},
                },
                {
                    "id": "priority",
                    "kind": "condition",
                    "label": "Needs priority response?",
                    "bindings": {"value": b("case", "priority")},
                    "equals": "high",
                    "position": {"x": 365.0, "y": 255.0},
                },
                {
                    "id": "draft",
                    "kind": "operation",
                    "label": "Draft service brief",
                    "operation": "model.summary.v1",
                    "bindings": {
                        "description": b("case", "description"),
                        "customer_name": b("customer", "customer_name"),
                    },
                    "position": {"x": 50.0, "y": 455.0},
                },
                {
                    "id": "publish",
                    "kind": "publish",
                    "label": "Save brief for review",
                    "bindings": {
                        "customer": b("customer", "customer_name"),
                        "summary": b("draft", "summary"),
                    },
                    "position": {"x": 50.0, "y": 655.0},
                },
                {
                    "id": "routine",
                    "kind": "publish",
                    "label": "Save routine case",
                    "bindings": {
                        "customer": b("customer", "customer_name"),
                        "case": b("case", "description"),
                    },
                    "position": {"x": 365.0, "y": 455.0},
                },
            ],
            "edges": [
                {"source": a, "target": z, "port": p}
                for a, z, p in [
                    ("case", "customer", "next"),
                    ("customer", "priority", "next"),
                    ("priority", "draft", "yes"),
                    ("priority", "routine", "no"),
                    ("draft", "publish", "next"),
                ]
            ],
        }
    )


def review_template() -> Workflow:
    """Separate opt-in demo; the original service and financial templates stay intact."""
    from workflow_studio_sdk import Edge, Node, Position, ReviewPolicy

    spec = template()
    spec.schema_version = 3
    spec.id, spec.name = "service-review", "Service brief with human review"
    spec.description = "Prepare a synthetic brief, pause for an independent reviewer, then save the approved packet."
    spec.nodes = [n for n in spec.nodes if n.id not in ("priority", "routine")]
    publish = next(n for n in spec.nodes if n.id == "publish")
    publish.label = "Save approved brief"
    spec.nodes.insert(
        -1,
        Node(
            id="review",
            kind="review",
            label="Review service brief",
            bindings=publish.bindings,
            review=ReviewPolicy(),
        ),
    )
    for index, node in enumerate(spec.nodes):
        node.position = Position(x=50.0 + (index % 2) * 315, y=55.0 + (index // 2) * 220)
    spec.edges = [
        Edge(source=a, target=b, port="approved" if a == "review" else "next")
        for a, b in zip(
            ["case", "customer", "draft", "review"],
            ["customer", "draft", "review", "publish"],
            strict=True,
        )
    ]
    return spec
