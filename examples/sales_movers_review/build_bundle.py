"""Build the portable sales movers starter from the definition the Studio offers."""

from workflow_studio_sdk import Scenario, WorkflowBundle
from workflow_studio_sdk.testkit import ReviewCase, ReviewSuite
from workflow_studio_server.packs.sales_movers_review import PACK
from workflow_studio_server.type_packs import build

# The reads, the rule and the request do not depend on the time. Keep generation reproducible.
EXAMPLE_TIME = "2026-01-01T00:00:00+00:00"


def starter_documents() -> tuple[WorkflowBundle, ReviewSuite]:
    """Pin the type's one variant and carry its type, rule, operations and examples."""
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
