"""Independent pilot regressions for decision and run response boundaries."""

from types import SimpleNamespace

import pytest
from workflow_studio_sdk import Client, DecisionRequest, StudioRequestError
from workflow_studio_sdk.contracts import digest

RUN = "run_" + "a" * 24
RELEASE = "rel_" + "b" * 24
RECEIPT = "rcp_" + "c" * 24
REVIEW = "rev_" + "d" * 24


def completed():
    return {
        "id": RUN,
        "workflow_name": "Synthetic review",
        "release_id": RELEASE,
        "version": 1,
        "release_digest": "f" * 64,
        "inputs": {},
        "status": "completed",
        "steps": [],
        "receipts": {"publish": RECEIPT},
        "result": {
            "fields": {"summary": "Synthetic"},
            "origins": {"summary": "caller"},
            "receipt_id": RECEIPT,
            "review": "pending",
        },
        "reason": None,
        "created_at": "2026-11-10T00:00:00Z",
        "finished_at": "2026-11-10T00:01:00Z",
    }


def client_for(value):
    return Client(
        SimpleNamespace(
            request=lambda method, path, **kwargs: SimpleNamespace(
                status_code=200,
                json=lambda: {"csrf": "synthetic-session"} if path == "/api/session" else value,
            )
        )
    )


@pytest.mark.parametrize("status", ["pending", "approved", "rejected", "expired"])
def test_completed_review_cannot_be_presented_as_unapproved(status):
    value = completed()
    value["approval"] = {"review_id": REVIEW, "packet_digest": "e" * 64, "status": status}
    with pytest.raises(StudioRequestError):
        client_for(value).get_run(RUN)


def test_legacy_completed_result_and_approved_review_remain_readable():
    value = completed()
    assert client_for(value).get_run(RUN).result.review == "pending"
    value["approval"] = {
        "review_id": REVIEW,
        "packet_digest": "e" * 64,
        "status": "approved",
    }
    value["result"]["review"] = "approved"
    assert client_for(value).get_run(RUN).result.review == "approved"


@pytest.mark.parametrize("reason", [" ", "x" * 501])
def test_mutated_decision_is_validated_before_transport(reason):
    client = client_for(None)
    calls = []
    client.transport = SimpleNamespace(request=lambda *args, **kwargs: calls.append(kwargs))
    request = DecisionRequest(
        packet_digest="e" * 64,
        decision="approve",
        reason="Reviewed synthetic evidence",
        idempotency_key="pilot-decision-001",
    )
    request.reason = reason
    with pytest.raises(StudioRequestError):
        client.decide_review(REVIEW, request)
    assert calls == []


@pytest.mark.parametrize("lost_ack", [False, True])
def test_inflight_decision_keeps_the_dispatched_request_and_key(lost_ack):
    packet = {
        "schema_version": 1,
        "id": REVIEW,
        "run_id": RUN,
        "workflow_id": "synthetic-review",
        "release_id": RELEASE,
        "release_digest": "f" * 64,
        "node_id": "review",
        "submitter": "author",
        "fields": {"summary": "Synthetic proposal"},
        "origins": {"summary": "caller"},
        "receipt_digests": {},
        "created_at": "2026-11-10T00:00:00Z",
        "expires_at": "2026-11-10T01:00:00Z",
        "evidence_max_age_seconds": 86400,
    }
    request = DecisionRequest(
        packet_digest=digest(packet),
        decision="approve",
        reason="Reviewed synthetic evidence",
        idempotency_key="pilot-decision-001",
    )
    client = client_for(None)
    calls = []

    def send(method, path, **kwargs):
        sent = dict(kwargs["json"])
        calls.append(sent)
        request.reason = "Changed after dispatch"
        request.idempotency_key = "changed-decision-001"
        if lost_ack:
            raise RuntimeError("SENSITIVE-TRANSPORT")
        result = {
            "packet": packet,
            "packet_digest": digest(packet),
            "status": "approved",
            "decision": {
                "id": "dec_" + "e" * 24,
                "reviewer": "reviewer",
                "role": "reviewer",
                "decided_at": "2026-11-10T00:01:00Z",
                **sent,
            },
        }
        return SimpleNamespace(status_code=200, json=lambda: result)

    client.transport = SimpleNamespace(request=send)
    if lost_ack:
        with pytest.raises(StudioRequestError) as error:
            client.decide_review(REVIEW, request)
        assert error.value.request_key == "pilot-decision-001"
        assert "SENSITIVE" not in str(error.value)
    else:
        assert (
            client.decide_review(REVIEW, request).decision.reason == "Reviewed synthetic evidence"
        )
    assert len(calls) == 1
