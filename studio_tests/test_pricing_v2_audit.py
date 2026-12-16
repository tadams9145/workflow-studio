"""Exercise final v2 authority through synthetic token sign-in and the Auditor routes."""

import pytest
from workflow_studio_server.contracts import digest
from workflow_studio_server.pricing_v2 import admission

from studio_tests import entra_fixtures as fx
from studio_tests.test_pricing_v2_token_mode import (
    MERCURY,
    PRICE_DIFFERS,
    ROOT,
    _approve_shipped_parts,
    _grant,
    _ok,
    _release,
    _send,
    _status,
)
from studio_tests.test_pricing_v2_token_mode import (
    studio as studio,
)

TEAM = "lab"
AUDITOR = "00000000-0000-4000-8000-000000000099"
REASON = "Synthetic private return reason"


@pytest.fixture
def pending_review(studio):
    service, caller = studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    requester = caller(fx.person(fx.REQUESTER, "Requester"))
    reviewer = caller(fx.person(fx.REVIEWER, "Reviewer"))
    auditor = caller(fx.person(AUDITOR, "Auditor"))
    _approve_shipped_parts(owner)
    _release(analyst, owner)
    for person in (fx.REQUESTER, fx.REVIEWER):
        _grant(owner, person, MERCURY)
    run_id = _status(requester, _send(requester, PRICE_DIFFERS.acr_id, "audit-one"))["run_id"]
    path = f"{ROOT}/runs/{run_id}"
    packet = _ok(reviewer.get(f"{path}/packet"))
    return service, reviewer, auditor, run_id, path, packet["digest"]


@pytest.mark.parametrize("action", ["approve", "return"])
def test_token_decision_and_result_are_visible_and_verified_by_auditor(pending_review, action):
    s, reviewer, auditor, run_id, path, packet_digest = pending_review
    before = _ok(auditor.post("/api/audit/verify"))
    assert before["status"] == "ok"
    assert auditor.get(f"{path}/packet").status_code == 403
    request = {"action": action, "packet_digest": packet_digest}
    if action == "return":
        request["reason"] = REASON
    outcome = _ok(reviewer.post(f"{path}/decision", json=request))
    expected = ["review_decision", "save_result"] if action == "approve" else ["review_decision"]
    events = list(
        reversed(_ok(auditor.get("/api/audit", params={"actor": fx.REVIEWER, "object": run_id})))
    )
    assert [event["action"] for event in events] == expected
    assert all(
        event["target"] == event["request_id"] == run_id
        and event["packet_digest"] == packet_digest
        and event["actor"] == fx.REVIEWER
        and event["actor_kind"] == "person"
        for event in events
    )
    assert REASON not in str(events) and PRICE_DIFFERS.acr_id not in str(events)
    run, _, sequence = s.store.signed(admission.RUNS, run_id, TEAM)
    assert sequence == events[0]["sequence"]
    assert events[0]["digest"] == digest(run["decision"])
    if action == "approve":
        saved, _, sequence = s.store.signed(admission.RESULTS, run_id, TEAM)
        assert saved == outcome["result"] and sequence == events[1]["sequence"]
        assert events[1]["digest"] == digest(saved)
    else:
        assert outcome["result"] is None
        assert s.get(admission.RESULTS, run_id, TEAM, required=False) is None
    replay = reviewer.post(f"{path}/decision", json=request)
    assert replay.status_code == 409 and replay.json()["code"] == "not_in_review"
    assert _ok(auditor.post("/api/audit/verify")) == {
        "status": "ok",
        "sequence": before["sequence"] + len(expected),
    }


def test_approval_rolls_back_with_the_second_audit_write(pending_review, monkeypatch):
    s, reviewer, auditor, run_id, path, packet_digest = pending_review
    before = _ok(auditor.post("/api/audit/verify"))
    insert = s._insert

    def stop(kind, key, team, body):
        if kind == "security_audit" and body["action"] == "save_result":
            raise RuntimeError("synthetic interruption")
        return insert(kind, key, team, body)

    request = {"action": "approve", "packet_digest": packet_digest}
    with monkeypatch.context() as patch:
        patch.setattr(s, "_insert", stop)
        assert reviewer.post(f"{path}/decision", json=request).status_code == 500
    assert s.get(admission.RUNS, run_id, TEAM)["status"] == "in_review"
    assert s.get(admission.RESULTS, run_id, TEAM, required=False) is None
    assert _ok(auditor.post("/api/audit/verify")) == before
    assert _ok(reviewer.post(f"{path}/decision", json=request))["status"] == "approved"


@pytest.mark.parametrize("kind", [admission.RUNS, admission.RESULTS])
def test_auditor_detects_v2_authority_removed_or_rewritten(pending_review, kind):
    s, reviewer, auditor, run_id, path, packet_digest = pending_review
    _ok(
        reviewer.post(
            f"{path}/decision", json={"action": "approve", "packet_digest": packet_digest}
        )
    )
    assert _ok(auditor.post("/api/audit/verify"))["status"] == "ok"
    with s.store.write() as tx:
        if kind == admission.RUNS:
            body, _, sequence = s.store.signed(kind, run_id, TEAM)
            body["decision"]["reviewer"] = "other-synthetic-reviewer"
            tx.put(kind, run_id, TEAM, body, sequence=sequence)
        else:
            tx.delete(kind, run_id, TEAM)
    assert _ok(auditor.post("/api/audit/verify"))["status"] == "integrity_failed"


def test_preexisting_v2_outcome_is_reported_without_fabricating_events(pending_review):
    s, reviewer, auditor, run_id, path, packet_digest = pending_review
    original = _ok(auditor.post("/api/audit/verify"))
    run = s.get(admission.RUNS, run_id, TEAM)
    # Simulate the previously shipped write path, including its zero audit sequence.
    from workflow_studio_server.pricing_v2.packet import saved_result

    with s.store.write() as tx:
        run["status"] = "approved"
        run["decision"] = {
            "reviewer": fx.REVIEWER,
            "action": "approve",
            "at": s.clock(),
            "packet_digest": packet_digest,
            "not_raiser_confirmed": False,
        }
        tx.put(admission.RUNS, run_id, TEAM, run)
        tx.put(admission.RESULTS, run_id, TEAM, saved_result(run["packet"]))
    report = _ok(auditor.post("/api/audit/verify"))
    assert report["status"] == "integrity_failed"
    assert report["reason"] == "pricing_v2_unattested"
    assert s.audit_chain.tail(TEAM)["sequence"] == original["sequence"]
    replay = reviewer.post(f"{path}/decision", json={"action": "approve"})
    assert replay.status_code == 409 and replay.json()["code"] == "not_in_review"
