"""Exercise the packaged pricing starter through the public CLI."""

import json

from workflow_studio_sdk import WorkflowBundle
from workflow_studio_sdk.bundles import Scenario
from workflow_studio_sdk.cli import main
from workflow_studio_sdk.contracts import digest
from workflow_studio_sdk.testkit import ReviewSuite
from workflow_studio_server import pricing_demo


def test_pricing_starter_scaffolds_the_canonical_bundle(tmp_path, capsys):
    project = tmp_path / "pricing"
    assert main(["init", str(project), "--template", "pricing-review"]) == 0
    assert json.loads(capsys.readouterr().out)["workflow"] == pricing_demo.WORKFLOW_ID

    cases = pricing_demo.example_cases()
    expected = WorkflowBundle.build(
        pricing_demo.workflow(),
        pricing_demo.operations(),
        [Scenario(name=case.name, inputs=case.inputs, status="awaiting_review") for case in cases],
    )
    bundle = WorkflowBundle.load((project / "workflow.bundle.json").read_bytes())
    assert bundle.digest == expected.digest
    from workflow_studio_server.validation import validate

    assert validate(bundle.content.workflow, {op.id: op for op in bundle.content.operations}) == []
    suite = ReviewSuite.load((project / "review-cases.json").read_bytes(), bundle)
    assert [(case.name, case.exercise, digest(case.inputs)) for case in suite.cases] == [
        (case.name, case.action, digest(case.inputs)) for case in cases
    ]


def test_pricing_starter_runs_and_records_independent_review(tmp_path, monkeypatch, capsys):
    project = tmp_path / "pricing"
    assert main(["init", str(project), "--template", "pricing-review"]) == 0
    capsys.readouterr()
    monkeypatch.chdir(project)

    status = main(["test"])
    report = json.loads(capsys.readouterr().out)
    assert status == 0, report
    assert report["passed"]
    assert report["forbidden_attempts"] == 0
    assert [(row["name"], row["status"]) for row in report["cases"]] == [
        (case.name, "awaiting_review") for case in pricing_demo.example_cases()
    ]
    assert [
        (row["name"], row["exercise"], row["route"], row["outcome"], row["status"])
        for row in report["review_cases"]
    ] == [
        (
            case.name,
            case.action,
            case.expected_route,
            case.expected_outcome,
            "completed" if case.action == "approve" else "rejected",
        )
        for case in pricing_demo.example_cases()
    ]


def test_rehearsal_refreshes_the_cited_dossier_without_modifying_the_saved_example():
    import copy

    from workflow_studio_server import finance_domain, pricing_demo

    source = pricing_demo.example_cases()[1].inputs
    before = copy.deepcopy(source)
    now = "2026-12-03T19:00:00Z"
    fresh = pricing_demo.refresh_test_input(source, now)
    assert source == before and fresh["dossier"]["source_as_of"] == now
    finance_domain.validate_freshness(fresh["dossier"], now)
    assert finance_domain.evaluate(fresh["dossier"])["route"]["action"] == "return"
    # A broken citation must stay broken when the test date is advanced.
    source["dossier"]["documents"][0]["text"] = "uncited synthetic data"
    invalid = pricing_demo.refresh_test_input(source, now)
    assert invalid["dossier"]["documents"][0]["text"] == "uncited synthetic data"
