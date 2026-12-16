"""Regenerate the packaged pricing starter from the canonical demo factory."""

import json
from pathlib import Path

from workflow_studio_sdk import WorkflowBundle
from workflow_studio_sdk.bundles import Scenario
from workflow_studio_sdk.testkit import ReviewCase, ReviewSuite
from workflow_studio_server import pricing_demo

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/pricing-review"


def main() -> None:
    cases = pricing_demo.example_cases()
    bundle = WorkflowBundle.build(
        pricing_demo.workflow(),
        pricing_demo.operations(),
        [Scenario(name=case.name, inputs=case.inputs, status="awaiting_review") for case in cases],
    )
    suite = ReviewSuite(
        cases=[
            ReviewCase(name=case.name, inputs=case.inputs, exercise=case.action) for case in cases
        ]
    )
    TEMPLATE.mkdir(exist_ok=True)
    (TEMPLATE / "workflow.bundle.json").write_bytes(bundle.dumps().encode("utf-8"))
    (TEMPLATE / "review-cases.json").write_text(
        json.dumps(suite.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
