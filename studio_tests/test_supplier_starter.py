"""The supplier starter scaffolds as an offline, pinned SDK bundle."""

from pathlib import Path

from eva_workflow_sdk import WorkflowBundle, starter
from eva_workflow_sdk.certified_types import carried
from eva_workflow_sdk.testkit import ReviewSuite
from eva_workflow_sdk.validation import validate


def test_supplier_starter_scaffolds_an_offline_bundle_and_both_decisions(tmp_path: Path) -> None:
    assert "supplier-onboarding" in starter.TEMPLATES
    scaffolded = starter.init_project(tmp_path, "supplier-onboarding")
    bundle = WorkflowBundle.load((tmp_path / starter.STARTER_BUNDLE).read_bytes())
    assert bundle.digest == scaffolded.digest
    workflow = bundle.content.workflow
    definitions = carried(workflow, bundle.content.certified_type)
    assert definitions[0].id == "supplier-onboarding"
    assert not validate(
        workflow, {op.id: op for op in bundle.content.operations}, types=definitions
    )
    suite = ReviewSuite.model_validate_json((tmp_path / starter.STARTER_REVIEW_CASES).read_bytes())
    assert {case.exercise for case in suite.cases} == {"approve", "reject"}
    assert [(case.name, case.inputs) for case in suite.cases] == [
        (case.name, case.inputs) for case in bundle.content.tests
    ]
