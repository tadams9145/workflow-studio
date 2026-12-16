"""Exercise the Finance catalog against a disposable Studio through the public SDK."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from typing import Literal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from workflow_studio_sdk import (
    Client,
    DecisionRequest,
    ReleaseResponse,
    StudioRequestError,
    WorkflowBundle,
)
from workflow_studio_sdk.contracts import digest
from workflow_studio_server.api import create_app
from workflow_studio_server.developer import run_bundle_tests
from workflow_studio_server.runtime import Studio

from examples.finance_review.catalog import install, make_bundle, queue_records
from studio_tests.security_fixtures import install_fixture

_BUNDLE_PATH = Path(__file__).resolve().parents[1] / "examples/finance_review/workflow.bundle.json"


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[tuple[Studio, Client, Client, ReleaseResponse]]:
    studio = Studio(tmp_path / "finance.sqlite")
    author_code, reviewer_code = token_urlsafe(24), token_urlsafe(24)
    app = create_app(
        studio,
        fixture_access={author_code: ("lab", "author"), reviewer_code: ("lab", "reviewer")},
    )
    try:
        with TestClient(app) as author_transport, TestClient(app) as reviewer_transport:
            author, reviewer = Client(author_transport), Client(reviewer_transport)
            author.sign_in_fixture(author_code)
            reviewer.sign_in_fixture(reviewer_code)
            yield studio, author, reviewer, install_fixture(install, author)
    finally:
        studio.close()


def test_checked_bundle_validates_and_rehearses_all_scenarios() -> None:
    bundle = WorkflowBundle.load(_BUNDLE_PATH.read_bytes())
    assert bundle == make_bundle()
    report = run_bundle_tests(bundle)
    assert report["passed"], report
    assert report["case_count"] == 6


@pytest.mark.parametrize(
    "scenario, decision", [("continue", "approve"), ("return", "approve"), ("continue", "reject")]
)
def test_exact_packet_and_independent_decision(
    workspace: tuple[Studio, Client, Client, ReleaseResponse],
    scenario: str,
    decision: Literal["approve", "reject"],
) -> None:
    studio, author, reviewer, release = workspace
    row = next(row for row in queue_records() if row["scenario"] == scenario)
    inputs = {
        "acr_id": row["acr_id"],
        "revision": row["revision"],
        "agreement_id": row["agreement_id"],
    }
    run = author.submit_run(release["id"], inputs, "finance-submission-001")
    assert studio.work_next()
    pending = author.get_run(run.id)
    assert pending.status == "awaiting_review"
    assert pending.result is None and pending.approval is not None
    packet = reviewer.get_review(pending.approval.review_id)
    assert packet.packet.run_id == run.id
    assert packet.packet.release_digest == release["digest"]
    assert packet.packet.submitter == "author"
    assert set(packet.packet.fields) == {
        *inputs,
        "recommendation",
        "guideline_version",
        "findings",
        "source_as_of",
        "synthetic",
    }
    assert {key: packet.packet.fields[key] for key in inputs} == inputs
    assert packet.packet.fields["recommendation"] == scenario
    assert packet.packet.fields["guideline_version"] == "synthetic-acr-guidelines-v1"
    assert packet.packet.fields["source_as_of"] == row["source_as_of"]
    assert packet.packet.fields["synthetic"] is True
    assert len(packet.packet.fields["findings"]) == 1
    assert len(packet.packet.receipt_digests) == 3
    for receipt_id, expected_digest in packet.packet.receipt_digests.items():
        receipt = author.get_evidence(run.id, receipt_id)
        assert digest(receipt.model_dump(mode="json", exclude_unset=True)) == expected_digest

    request = DecisionRequest(
        packet_digest=packet.packet_digest,
        decision=decision,
        reason="I reviewed the exact fictional ACR assessment and source receipts.",
        idempotency_key="finance-decision-001",
    )
    with pytest.raises(ValidationError):
        DecisionRequest.model_validate({**request.model_dump(), "reason": " "})
    # Give the submitter both permissions to exercise the independent-person check itself.
    studio.put(
        "principal",
        "author",
        "lab",
        {"enabled": True, "permissions": ["read", "author", "submit", "review"]},
    )
    with pytest.raises(StudioRequestError) as denied:
        author.decide_review(packet.packet.id, request)
    assert denied.value.status_code == 403
    with pytest.raises(StudioRequestError) as mismatch:
        reviewer.decide_review(
            packet.packet.id, request.model_copy(update={"packet_digest": "0" * 64})
        )
    assert mismatch.value.status_code == 409
    assert reviewer.get_review(packet.packet.id) == packet

    decided = reviewer.decide_review(packet.packet.id, request)
    assert decided.decision is not None and decided.decision.reviewer == "reviewer"
    assert decided.decision.packet_digest == packet.packet_digest
    assert studio.work_next()
    final = author.get_run(run.id)
    if decision == "approve":
        assert final.status == "completed" and final.result is not None
        assert final.result.review == "approved"
        assert final.result.fields == packet.packet.fields
        assert final.result.origins == packet.packet.origins
        receipt = author.get_evidence(run.id, final.result.receipt_id)
        assert receipt.node_id == "publish"
        assert receipt.payload == packet.packet.fields
    else:
        assert final.status == "rejected" and final.result is None
        assert "publish" not in final.receipts
    assert not studio.work_next()


@pytest.mark.parametrize(
    "case_name, blocked_node",
    [
        ("stale-source", "lookup"),
        ("missing-agreement", "agreement"),
        ("mismatched-revision", "lookup"),
        ("mismatched-agreement", "lookup"),
    ],
)
def test_source_failure_stops_before_review(
    workspace: tuple[Studio, Client, Client, ReleaseResponse], case_name: str, blocked_node: str
) -> None:
    studio, author, reviewer, release = workspace
    case = next(case for case in make_bundle().content.tests if case.name == case_name)
    run = author.submit_run(release["id"], case.inputs, "finance-blocked-001")
    assert studio.work_next()
    run = author.get_run(run.id)
    if blocked_node == "agreement":
        # A refusal later in the run, after the lookup admitted it, holds the run as waiting
        # for the source (06-SPECS.md 4.4) until the source answers or 24 hours pass.
        from datetime import UTC, datetime, timedelta

        from workflow_studio_server.runtime import SOURCE_WAIT_CLOSED

        assert run.status == "queued" and run.result is None and run.approval is None
        assert studio.get("run", run.id, "lab")["_source_hold"]["code"] == case.reason
        studio.hold_clock = lambda: datetime.now(UTC) + timedelta(hours=25)
        studio.work_next()
        run = author.get_run(run.id)
        assert run.status == "blocked" and run.reason is not None
        assert run.reason.code == SOURCE_WAIT_CLOSED
    else:
        assert run.status == "blocked" and run.reason is not None
        assert run.reason.code == case.reason
        assert run.steps[-1].node_id == blocked_node
    assert run.result is None and run.approval is None
    assert reviewer.reviews() == []


@pytest.mark.parametrize("fault", ["review_evidence_stale", "review_expired"])
def test_time_limits_block_publication(
    workspace: tuple[Studio, Client, Client, ReleaseResponse], fault: str
) -> None:
    studio, author, reviewer, release = workspace
    inputs = make_bundle().content.workflow.example_input
    run = author.submit_run(release["id"], inputs, "finance-time-limit-001")
    assert studio.work_next()
    pending = author.get_run(run.id)
    assert pending.approval is not None
    record = reviewer.get_review(pending.approval.review_id)
    packet = record.packet
    if fault == "review_evidence_stale":
        reviewer.decide_review(
            packet.id,
            DecisionRequest(
                packet_digest=record.packet_digest,
                decision="approve",
                reason="Reviewed the fictional assessment while the evidence was current.",
                idempotency_key="finance-time-decision-001",
            ),
        )
        now = datetime.fromisoformat(packet.created_at) + timedelta(
            seconds=packet.evidence_max_age_seconds + 1
        )
        studio.clock = now.isoformat
    else:
        studio.clock = lambda: packet.expires_at
    studio.work_next()
    blocked = author.get_run(run.id)
    assert (
        blocked.status == "blocked" and blocked.reason is not None and blocked.reason.code == fault
    )
    assert blocked.result is None and "publish" not in blocked.receipts
