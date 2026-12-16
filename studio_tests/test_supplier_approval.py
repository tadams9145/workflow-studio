"""Second-team reuse of exact existing connector contracts and public approval APIs."""

from pathlib import Path

from workflow_studio_sdk import WorkflowBundle
from workflow_studio_sdk.contracts import digest

from examples.supplier_approval.build_bundle import make_bundle
from examples.supplier_review.build_bundle import make_connector


def test_supplier_approval_preserves_existing_connector_contracts():
    bundle = make_bundle()
    assert {op.id: digest(op) for op in bundle.content.operations} == {
        op.id: digest(op) for op in make_connector().operations
    }
    delivered = WorkflowBundle.load(
        Path("examples/supplier_approval/workflow.bundle.json").read_bytes()
    )
    assert delivered.digest == bundle.digest


def test_supplier_approval_application_uses_public_api_through_restart():
    from scripts.supplier_approval_demo import demonstrate

    report = demonstrate()
    assert report["passed"] and report["same_packet_after_restart"]
    assert report["author_and_observer_denied"]
    assert report["exact_reviewed_fields"] and report["submission_replay"]
    assert report["forbidden_attempts"] == 0
