"""Qualify the synthetic pricing draft through the same three cases as the analyst."""

from workflow_studio_server import pricing_cases, pricing_demo
from workflow_studio_server.runtime import Studio


def qualify_pricing_draft(studio: Studio, revision: int) -> None:
    workflow = pricing_demo.WORKFLOW_ID
    tested = pricing_cases.run_tests(
        studio,
        "lab",
        "analyst",
        workflow,
        pricing_cases.CaseRunRequest(revision=revision, cases=pricing_demo.example_cases()),
    )
    assert tested.run is not None and tested.can_confirm, tested.blockers
    confirmed = pricing_cases.confirm(
        studio,
        "lab",
        "analyst",
        workflow,
        pricing_cases.ConfirmRequest(
            revision=revision,
            results_digest=tested.run.results_digest,
            summary_digest=tested.summary.digest,
        ),
    )
    assert confirmed.ready, confirmed.blockers
