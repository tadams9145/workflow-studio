"""Portable SDK-only approval workflow; no Studio or graph runtime imports."""

import argparse
from pathlib import Path

from workflow_studio_sdk import (
    Binding,
    Edge,
    FieldSpec,
    FixtureCase,
    Node,
    Operation,
    ReviewPolicy,
    Scenario,
    Workflow,
    WorkflowBundle,
)


def make_bundle() -> WorkflowBundle:
    operation = Operation(
        schema_version=2,
        id="approval.proposal.v1",
        label="Read synthetic proposal",
        description="Two fictional cases; no connected data source or external action.",
        connection="synthetic-fixture",
        inputs=[FieldSpec(name="proposal_id")],
        outputs=[FieldSpec(name="supplier"), FieldSpec(name="amount", format="decimal")],
        example_input={"proposal_id": "PROPOSAL-01"},
        fixture_response={"supplier": "Fictional Pine Supply", "amount": "1250.00"},
        fixture_cases=[
            FixtureCase(
                inputs={"proposal_id": "PROPOSAL-01"},
                response={"supplier": "Fictional Pine Supply", "amount": "1250.00"},
            ),
            FixtureCase(inputs={"proposal_id": "PROPOSAL-STALE"}, error="stale_source"),
        ],
    )
    fields = {name: Binding(source="lookup", field=name) for name in ("supplier", "amount")}
    workflow = Workflow(
        schema_version=3,
        id="approval-sdk-example",
        name="Synthetic proposal approval",
        description="A reusable SDK example that pauses for an independent reviewer.",
        inputs=operation.inputs,
        example_input=operation.example_input,
        nodes=[
            Node(
                id="lookup",
                kind="operation",
                label=operation.label,
                operation=operation.id,
                bindings={"proposal_id": Binding(source="input", field="proposal_id")},
            ),
            Node(
                id="review",
                kind="review",
                label="Review exact proposal",
                bindings=fields,
                review=ReviewPolicy(expires_after_seconds=3600, evidence_max_age_seconds=3600),
            ),
            Node(id="save", kind="publish", label="Save approved proposal", bindings=fields),
        ],
        edges=[
            Edge(source="lookup", target="review"),
            Edge(source="review", port="approved", target="save"),
        ],
    )
    return WorkflowBundle.build(
        workflow,
        [operation],
        [
            Scenario(
                name="pause-for-review",
                inputs={"proposal_id": "PROPOSAL-01"},
                status="awaiting_review",
            ),
            Scenario(
                name="stale-before-review",
                inputs={"proposal_id": "PROPOSAL-STALE"},
                status="blocked",
                reason="stale_source",
            ),
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    make_bundle().write(args.output)
