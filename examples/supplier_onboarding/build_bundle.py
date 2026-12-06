"""Build the portable supplier starter from the definition offered by Studio."""

from eva_workflow_sdk import Scenario, WorkflowBundle
from eva_workflow_sdk.testkit import ReviewCase, ReviewSuite

from studio_lab.packs.supplier_onboarding import PACK
from studio_lab.type_packs import build

# The registry, rule and request are time independent. Keep generation reproducible.
EXAMPLE_TIME = "2026-01-01T00:00:00+00:00"


def starter_documents() -> tuple[WorkflowBundle, ReviewSuite]:
    """Pin the draft-enabled variant and carry its type, rule, operations and examples."""
    kind = PACK.descriptor
    workflow = kind.templates()[0].model_copy(update={"certified_type": kind.pin()})
    cases = [
        ReviewCase(
            name=case.name,
            inputs=build(PACK, case, EXAMPLE_TIME),
            exercise=case.action,
            expected_fields=case.expected if case.action == "approve" else {},
        )
        for case in PACK.cases
    ]
    bundle = WorkflowBundle.build(
        workflow,
        list(PACK.operations),
        [Scenario(name=case.name, inputs=case.inputs, status="awaiting_review") for case in cases],
        certified_type=kind,
    )
    return bundle, ReviewSuite(cases=cases)
