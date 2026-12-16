"""Build checked bundles for the versioned, synthetic Finance candidates."""

from workflow_studio_sdk import Operation, Workflow, WorkflowBundle

from examples.finance_review.catalog import make_bundle as make_baseline_bundle

_GUIDELINE_VERSION = "synthetic-acr-guidelines-v2"


def make_bundle(*, breaking: bool = False) -> WorkflowBundle:
    """Build either the changed-behavior example or its incompatible output variant."""
    baseline = make_baseline_bundle().content
    lookup, agreement, assessment = baseline.operations
    operation_ids = {
        operation.id: operation.id.removesuffix(".v1") + ".v2" for operation in baseline.operations
    }

    changed_assessment = assessment.model_dump()
    for response in [
        changed_assessment["fixture_response"],
        *(case["response"] for case in changed_assessment["fixture_cases"]),
    ]:
        response["guideline_version"] = _GUIDELINE_VERSION
        if response["acr_id"] == "ACR-4101":
            response["recommendation"] = "return"
            response["findings"] = [
                "The fictional v2 fixture requires a separate revision rationale. "
                "Add it to the fictional agreement and resubmit this ACR."
            ]

    operations = [
        Operation.model_validate({**document, "id": operation_ids[document["id"]]})
        for document in [lookup.model_dump(), agreement.model_dump(), changed_assessment]
    ]
    spec = baseline.workflow.model_dump()
    for node in spec["nodes"]:
        if node["kind"] == "operation":
            node["operation"] = operation_ids[node["operation"]]
        if breaking and node["kind"] in {"review", "publish"}:
            del node["bindings"]["guideline_version"]

    scenarios = baseline.tests
    scenarios[0] = scenarios[0].model_copy(update={"name": "changed-fixture-awaits-review"})
    return WorkflowBundle.build(Workflow.model_validate(spec), operations, scenarios)
