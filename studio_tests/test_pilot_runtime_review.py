"""Independent pilot review regressions; all databases are disposable."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from workflow_studio_sdk import DecisionRequest, ReviewRecord
from workflow_studio_server import reviews
from workflow_studio_server.fixtures import review_template
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import publish_active


class InterruptedProcess(BaseException):
    """A process stop bypasses runtime exception handling."""


@pytest.mark.parametrize("interruptions", [4, 5])
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_review_continuation_cannot_exceed_total_worker_claims(
    tmp_path: Path, interruptions, action
):
    path = tmp_path / "claim-limit.sqlite"
    service = Studio(path)
    spec = review_template()
    service.save("lab", spec, 0)
    release = publish_active(service, "lab", spec.id, 1)
    accepted = service.submit("lab", release["id"], {"case_id": "CASE-1042"}, "claim-limit-run")
    run_id = accepted["id"]

    def stop_after_claim(stage: str, *_):
        if stage == "claimed":
            raise InterruptedProcess()

    try:
        for _ in range(interruptions):
            service._boundary = stop_after_claim
            with pytest.raises(InterruptedProcess):
                service.work_next()
            service.close()
            service = Studio(path)
        assert service.work_next()
        waiting = service.view("lab", run_id)
        assert waiting["status"] == "awaiting_review"
        assert waiting["execution"]["attempt"] == interruptions + 1
        packet = ReviewRecord.model_validate(service.items("review", "lab")[0])
        decision = reviews.decide(
            service,
            "lab",
            "reviewer",
            packet.packet.id,
            DecisionRequest(
                packet_digest=packet.packet_digest,
                decision=action,
                reason="Reviewed the exact synthetic proposal.",
                idempotency_key="claim-limit-decision",
            ),
        )
        assert decision["status"] == ("approved" if action == "approve" else "rejected")
        assert service.work_next()
        final = service.view("lab", run_id)
        assert final["execution"]["attempt"] == 6
        assert final["approval"]["status"] == decision["status"]
        if interruptions == 5:
            assert final["status"] == "blocked"
            assert final["reason"]["code"] == "recovery_limit"
            assert final["result"] is None
            assert "review" not in final["receipts"] and "publish" not in final["receipts"]
        else:
            assert final["status"] == ("completed" if action == "approve" else "rejected")
            assert (
                final["result"] is None
                if action == "reject"
                else final["result"]["review"] == "approved"
            )
        assert not service.work_next()
    finally:
        service.close()


@pytest.mark.parametrize("when", ["resume", "commit"])
def test_submitter_revocation_after_approval_preserves_decision_without_result(tmp_path, when):
    service = Studio(tmp_path / "submitter-revoked.sqlite")
    try:
        spec = review_template()
        service.save("lab", spec, 0)
        release = publish_active(service, "lab", spec.id, 1)
        accepted = service.submit("lab", release["id"], {"case_id": "CASE-1042"}, "revoked-run")
        assert service.work_next()
        packet = ReviewRecord.model_validate(service.items("review", "lab")[0])
        request = DecisionRequest(
            packet_digest=packet.packet_digest,
            decision="approve",
            reason="Checked the proposal before submitter revocation.",
            idempotency_key="revoked-decision",
        )
        recorded = reviews.decide(service, "lab", "reviewer", packet.packet.id, request)

        def revoke():
            service.put(
                "principal", "author", "lab", {"enabled": True, "permissions": ["read", "author"]}
            )

        if when == "resume":
            revoke()
        else:
            service._boundary = lambda stage, _, node="": (
                revoke() if stage == "before_commit" and node == "publish" else None
            )
        assert service.work_next()
        final = service.view("lab", accepted["id"])
        assert final["status"] == "blocked" and final["reason"]["code"] == "access_revoked"
        assert final["result"] is None and "publish" not in final["receipts"]
        assert reviews.record(service, "lab", packet.packet.id) == recorded
    finally:
        service.close()


def test_completed_approval_remains_historical_after_expiry_and_revocation(tmp_path):
    service = Studio(tmp_path / "historical.sqlite")
    try:
        spec = review_template()
        service.save("lab", spec, 0)
        release = publish_active(service, "lab", spec.id, 1)
        run = service.submit("lab", release["id"], {"case_id": "CASE-1042"}, "historical-run")
        assert service.work_next()
        packet = ReviewRecord.model_validate(service.items("review", "lab")[0])
        reviews.decide(
            service,
            "lab",
            "reviewer",
            packet.packet.id,
            DecisionRequest(
                packet_digest=packet.packet_digest,
                decision="approve",
                reason="Reviewed the exact proposal.",
                idempotency_key="historical-decision",
            ),
        )
        assert service.work_next()
        completed = service.view("lab", run["id"])
        assert completed["status"] == "completed"
        service.clock = lambda: (
            datetime.fromisoformat(packet.packet.expires_at) + timedelta(seconds=1)
        ).isoformat()
        service.put("principal", "reviewer", "lab", {"enabled": False, "permissions": []})
        assert not service.work_next()
        assert service.view("lab", run["id"]) == completed
    finally:
        service.close()
