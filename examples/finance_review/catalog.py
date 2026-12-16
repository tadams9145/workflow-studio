"""Portable, data-only fixtures for the synthetic ACR Finance Review Desk."""

from typing import Any, Literal, TypedDict

from workflow_studio_sdk import (
    Binding,
    Client,
    Edge,
    FieldSpec,
    FixtureCase,
    Node,
    Operation,
    Position,
    ReleaseResponse,
    ReviewPolicy,
    Scenario,
    ValueSchema,
    Workflow,
    WorkflowBundle,
)

_LOOKUP = "finance.acr.lookup.v1"
_AGREEMENT = "finance.agreement.facts.v1"
_ASSESS = "finance.guidelines.assess.v1"
_GUIDELINE_VERSION = "synthetic-acr-guidelines-v1"


class QueueRecord(TypedDict):
    acr_id: str
    revision: int
    agreement_id: str
    customer: str
    title: str
    source_as_of: str
    scenario: Literal["continue", "return", "stale_source", "missing_agreement"]


def queue_records() -> list[QueueRecord]:
    """Return fresh queue records for the four fictional ACRs."""
    return [
        {
            "acr_id": "ACR-4101",
            "revision": 3,
            "agreement_id": "AGR-7101",
            "customer": "Fictional Juniper Foods",
            "title": "Service term correction",
            "source_as_of": "2026-11-13T08:00:00Z",
            "scenario": "continue",
        },
        {
            "acr_id": "ACR-4102",
            "revision": 2,
            "agreement_id": "AGR-7102",
            "customer": "Fictional Alder Packaging",
            "title": "Scope description change",
            "source_as_of": "2026-11-13T08:15:00Z",
            "scenario": "return",
        },
        {
            "acr_id": "ACR-4103",
            "revision": 4,
            "agreement_id": "AGR-7103",
            "customer": "Fictional Hawthorn Markets",
            "title": "Service schedule correction",
            "source_as_of": "2026-11-10T08:00:00Z",
            "scenario": "stale_source",
        },
        {
            "acr_id": "ACR-4104",
            "revision": 1,
            "agreement_id": "AGR-7104",
            "customer": "Fictional Rowan Kitchens",
            "title": "Billing description change",
            "source_as_of": "2026-11-13T08:30:00Z",
            "scenario": "missing_agreement",
        },
    ]


def _inputs(row: QueueRecord) -> dict[str, Any]:
    return {
        "acr_id": row["acr_id"],
        "revision": row["revision"],
        "agreement_id": row["agreement_id"],
    }


def _identity_fields() -> list[FieldSpec]:
    return [
        FieldSpec(name="acr_id"),
        FieldSpec(name="revision", type="integer"),
        FieldSpec(name="agreement_id"),
    ]


def _lookup_fields() -> list[FieldSpec]:
    return [*_identity_fields(), FieldSpec(name="source_as_of")]


def _agreement_fields() -> list[FieldSpec]:
    return [*_lookup_fields(), FieldSpec(name="supporting_note", enum=["present", "missing"])]


def _result_fields() -> list[FieldSpec]:
    return [
        *_identity_fields(),
        FieldSpec(name="recommendation", enum=["continue", "return"]),
        FieldSpec(name="guideline_version"),
        FieldSpec(name="findings", type="array", items=ValueSchema(type="string")),
        FieldSpec(name="source_as_of"),
        FieldSpec(name="synthetic", type="boolean"),
    ]


def operations() -> list[Operation]:
    """Build the three Studio-editable operations from exact input fixtures."""
    ready, needs_changes, stale, missing = queue_records()
    ready_lookup = {**_inputs(ready), "source_as_of": ready["source_as_of"]}
    changes_lookup = {**_inputs(needs_changes), "source_as_of": needs_changes["source_as_of"]}
    missing_lookup = {**_inputs(missing), "source_as_of": missing["source_as_of"]}
    ready_facts = {**ready_lookup, "supporting_note": "present"}
    changes_facts = {**changes_lookup, "supporting_note": "missing"}
    ready_result = {
        **ready_lookup,
        "recommendation": "continue",
        "guideline_version": _GUIDELINE_VERSION,
        "findings": ["The fictional agreement includes the supporting note for this ACR revision."],
        "synthetic": True,
    }
    changes_result = {
        **changes_lookup,
        "recommendation": "return",
        "guideline_version": _GUIDELINE_VERSION,
        "findings": [
            "Add the missing supporting note to the fictional agreement and resubmit this ACR."
        ],
        "synthetic": True,
    }
    return [
        Operation(
            schema_version=2,
            id=_LOOKUP,
            label="Look up confirmed ACR revision",
            description="Match the ACR ID, revision and agreement ID against fictional source records.",
            connection="synthetic-fixture",
            inputs=_identity_fields(),
            outputs=_lookup_fields(),
            example_input=_inputs(ready),
            fixture_response=ready_lookup,
            fixture_cases=[
                FixtureCase(inputs=_inputs(ready), response=ready_lookup),
                FixtureCase(inputs=_inputs(needs_changes), response=changes_lookup),
                FixtureCase(inputs=_inputs(stale), error="stale_source"),
                FixtureCase(inputs=_inputs(missing), response=missing_lookup),
            ],
        ),
        Operation(
            schema_version=2,
            id=_AGREEMENT,
            label="Read synthetic agreement facts",
            description="Look up the supporting note for the exact fictional ACR revision and agreement.",
            connection="synthetic-fixture",
            inputs=_lookup_fields(),
            outputs=_agreement_fields(),
            example_input=ready_lookup,
            fixture_response=ready_facts,
            fixture_cases=[
                FixtureCase(inputs=ready_lookup, response=ready_facts),
                FixtureCase(inputs=changes_lookup, response=changes_facts),
                FixtureCase(inputs=missing_lookup, error="fixture_unavailable"),
            ],
        ),
        Operation(
            schema_version=2,
            id=_ASSESS,
            label="Assess against synthetic guidelines",
            description="Read a versioned fixture recommendation for the exact source facts. The rules are fictional.",
            connection="synthetic-fixture",
            inputs=_agreement_fields(),
            outputs=_result_fields(),
            example_input=ready_facts,
            fixture_response=ready_result,
            fixture_cases=[
                FixtureCase(inputs=ready_facts, response=ready_result),
                FixtureCase(inputs=changes_facts, response=changes_result),
            ],
        ),
    ]


def _bindings(source: str, fields: list[FieldSpec]) -> dict[str, Binding]:
    return {field.name: Binding(source=source, field=field.name) for field in fields}


def workflow() -> Workflow:
    """Build the editable graph with a single review of the exact publication fields."""
    return Workflow(
        schema_version=3,
        id="finance-acr-review",
        name="ACR Finance Review",
        description=(
            "Fictional ACR assessment for independent review and a local COE handoff. "
            "Springboard and SAP are disconnected."
        ),
        inputs=_identity_fields(),
        example_input=_inputs(queue_records()[0]),
        nodes=[
            Node(
                id="lookup",
                kind="operation",
                label="Look up confirmed ACR revision",
                operation=_LOOKUP,
                bindings=_bindings("input", _identity_fields()),
                position=Position(x=50, y=55),
            ),
            Node(
                id="agreement",
                kind="operation",
                label="Read synthetic agreement facts",
                operation=_AGREEMENT,
                bindings=_bindings("lookup", _lookup_fields()),
                position=Position(x=365, y=55),
            ),
            Node(
                id="assess",
                kind="operation",
                label="Assess against synthetic guidelines",
                operation=_ASSESS,
                bindings=_bindings("agreement", _agreement_fields()),
                position=Position(x=680, y=55),
            ),
            Node(
                id="review",
                kind="review",
                label="Review exact ACR assessment",
                bindings=_bindings("assess", _result_fields()),
                review=ReviewPolicy(expires_after_seconds=3600, evidence_max_age_seconds=1800),
                position=Position(x=680, y=275),
            ),
            Node(
                id="publish",
                kind="publish",
                label="Publish approved assessment",
                bindings=_bindings("assess", _result_fields()),
                position=Position(x=995, y=275),
            ),
        ],
        edges=[
            Edge(source="lookup", target="agreement"),
            Edge(source="agreement", target="assess"),
            Edge(source="assess", target="review"),
            Edge(source="review", port="approved", target="publish"),
        ],
    )


def make_bundle() -> WorkflowBundle:
    """Build a portable bundle with six offline runtime scenarios."""
    ready, needs_changes, stale, missing = queue_records()
    return WorkflowBundle.build(
        workflow(),
        operations(),
        [
            Scenario(
                name="continue-awaits-review", inputs=_inputs(ready), status="awaiting_review"
            ),
            Scenario(
                name="return-awaits-review", inputs=_inputs(needs_changes), status="awaiting_review"
            ),
            Scenario(
                name="stale-source", inputs=_inputs(stale), status="blocked", reason="stale_source"
            ),
            Scenario(
                name="missing-agreement",
                inputs=_inputs(missing),
                status="blocked",
                reason="fixture_unavailable",
            ),
            Scenario(
                name="mismatched-revision",
                inputs={**_inputs(ready), "revision": needs_changes["revision"]},
                status="blocked",
                reason="fixture_unavailable",
            ),
            Scenario(
                name="mismatched-agreement",
                inputs={**_inputs(ready), "agreement_id": needs_changes["agreement_id"]},
                status="blocked",
                reason="fixture_unavailable",
            ),
        ],
    )


def install(client: Client, *, approver: Client, activator: Client) -> ReleaseResponse:
    """Import, explicitly approve operations, and publish in a fresh synthetic workspace."""
    bundle = make_bundle()
    draft = client.import_bundle(bundle)
    for operation in bundle.content.operations:
        approver.approve(operation.id)
    release = client.publish(bundle.content.workflow.id, draft["revision"])
    activator.activate(release["id"])
    return release
