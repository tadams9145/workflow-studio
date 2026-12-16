"""BU-10 for pricing review version 2: retiring a suspended version closes its waiting reviews.

A version retired while suspended lets no waiting request be decided, so each review still
waiting on it is closed at once: it leaves the reviewer's inbox, its requester sees it closed,
nothing is saved, and the record may be requested again. A suspension alone, or a retirement
from active within its window, leaves reviews waiting as before. Closing is idempotent and
reaches reviews left waiting before this rule. Synthetic data only.
"""

from workflow_studio_server.pricing_v2 import admission

from studio_tests.test_pricing_v2_release_journey import DOCUMENT_CASE, ROOT, WORKFLOW, _release
from studio_tests.test_pricing_v2_release_journey import lab as lab


def _waiting(studio, login, key):
    release_id, owner = _release(studio, login)
    requester, reviewer = login("requester"), login("reviewer")
    body = {"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": key}
    reference = requester.post(f"{ROOT}/requests", json=body).json()["reference"]
    run_id = requester.get(f"{ROOT}/requests/{reference}").json()["run_id"]
    assert run_id in [row["id"] for row in reviewer.get(f"{ROOT}/inbox").json()]
    return release_id, owner, requester, reviewer, run_id


def _stored(studio, run_id):
    return studio.get(admission.RUNS, run_id, "lab")


def test_retiring_a_suspended_version_closes_its_waiting_reviews_at_once(lab):
    studio, login = lab
    release_id, owner, requester, reviewer, run_id = _waiting(studio, login, "closed-at-once")
    assert owner.post(f"/api/releases/{release_id}/quarantine").status_code == 200
    assert _stored(studio, run_id)["status"] == "in_review"  # a suspension alone keeps it
    assert owner.post(f"/api/releases/{release_id}/retire").status_code == 200

    # Closed in the retirement itself, before anyone reads it.
    run = _stored(studio, run_id)
    assert run["status"] == "closed" and run["closed"]["reason"] == "release_retired"
    assert run_id not in [row["id"] for row in reviewer.get(f"{ROOT}/inbox").json()]
    rows = requester.get(f"{ROOT}/requests").json()
    assert [row["run_status"] for row in rows if row.get("run_id") == run_id] == ["closed"]
    refused = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert (refused.status_code, refused.json()["code"]) == (409, "release_retired")
    assert studio.get(admission.RESULTS, run_id, "lab", required=False) is None
    assert "closed" not in admission.OPEN_OR_APPROVED  # the record may be requested again


def test_closing_is_idempotent(lab):
    studio, login = lab
    release_id, owner, _, reviewer, run_id = _waiting(studio, login, "idempotent")
    owner.post(f"/api/releases/{release_id}/quarantine")
    owner.post(f"/api/releases/{release_id}/retire")
    first = _stored(studio, run_id)
    for _ in range(2):
        reviewer.get(f"{ROOT}/inbox")
        reviewer.get(f"{ROOT}/runs/{run_id}")
        admission.close_retired(studio, "lab", release_id)
    assert _stored(studio, run_id) == first


def test_a_review_left_waiting_before_this_rule_is_closed_when_next_read(lab, monkeypatch):
    studio, login = lab
    release_id, owner, _, reviewer, run_id = _waiting(studio, login, "historical")
    owner.post(f"/api/releases/{release_id}/quarantine")
    # As an earlier Studio did: the retirement closed nothing of version 2.
    monkeypatch.setattr(admission, "close_retired", lambda s, team, release_id: 0)
    owner.post(f"/api/releases/{release_id}/retire")
    assert _stored(studio, run_id)["status"] == "in_review"
    monkeypatch.undo()
    assert run_id not in [row["id"] for row in reviewer.get(f"{ROOT}/inbox").json()]
    assert _stored(studio, run_id)["status"] == "closed"


def test_a_suspension_alone_keeps_reviews_waiting_for_restoration(lab):
    studio, login = lab
    release_id, owner, _, reviewer, run_id = _waiting(studio, login, "restored")
    owner.post(f"/api/releases/{release_id}/quarantine")
    reviewer.get(f"{ROOT}/inbox")
    assert _stored(studio, run_id)["status"] == "in_review"
    owner.post(f"/api/releases/{release_id}/restore")
    owner.post(f"/api/releases/{release_id}/activate")
    decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"


def test_a_retirement_from_active_keeps_reviews_open_in_its_window(lab):
    studio, login = lab
    release_id, owner, _, reviewer, run_id = _waiting(studio, login, "window")
    assert owner.post(f"/api/releases/{release_id}/retire").status_code == 200
    assert run_id in [row["id"] for row in reviewer.get(f"{ROOT}/inbox").json()]
    assert _stored(studio, run_id)["status"] == "in_review"
    decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"


def _closed(studio, login, key):
    release_id, owner, requester, reviewer, run_id = _waiting(studio, login, key)
    assert owner.post(f"/api/releases/{release_id}/quarantine").status_code == 200
    assert owner.post(f"/api/releases/{release_id}/retire").status_code == 200
    assert _stored(studio, run_id)["status"] == "closed"
    return release_id, requester, reviewer, run_id


def test_repeat_decisions_on_a_closed_review_are_refused_and_record_nothing(lab):
    studio, login = lab
    _, _, reviewer, run_id = _closed(studio, login, "repeat")
    entries = len(studio.audit_chain.entries("lab"))
    for body in (
        {"action": "approve"},
        {"action": "approve"},
        {"action": "return", "reason": "Synthetic reason."},
    ):
        refused = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json=body)
        assert (refused.status_code, refused.json()["code"]) == (409, "release_retired")
    assert len(studio.audit_chain.entries("lab")) == entries
    assert not _stored(studio, run_id).get("decision")
    assert studio.get(admission.RESULTS, run_id, "lab", required=False) is None
    assert studio.audit_chain.verify("lab")["status"] == "ok"


def test_a_closed_review_keeps_its_key_and_frees_its_record(lab):
    studio, login = lab
    _, requester, _, run_id = _closed(studio, login, "consumed")
    body = {"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": "consumed"}
    # The key stays consumed: sending it again names the same request and its closed run.
    first = [r for r in requester.get(f"{ROOT}/requests").json() if r.get("run_id") == run_id]
    replay = requester.post(f"{ROOT}/requests", json=body)
    assert replay.status_code == 202 and replay.json()["reference"] == first[0]["reference"]
    # The record has no open run now, so a new request for it may be admitted on an active
    # version, as after an expiry (section 8, admission step 3).
    run = _stored(studio, run_id)
    key = f"{run['request_id']}#{run['resubmission']}"
    assert admission._existing(studio, "lab", key, "requester") is None


def test_a_closed_review_goes_with_retention_like_an_expired_one(lab):
    from datetime import datetime, timedelta

    from workflow_studio_server import content_access

    studio, login = lab
    _, requester, _, run_id = _closed(studio, login, "retained")
    closed_at = datetime.fromisoformat(_stored(studio, run_id)["closed"]["at"])
    policy = content_access.RetentionPolicy(requests=timedelta(days=30))
    kept = {k: list(studio.keys(k, "lab", 10_000)) for k in admission.KEPT}

    early = content_access.run_retention(
        studio, "lab", policy, now=(closed_at + timedelta(days=29)).isoformat()
    )
    assert early is not None and run_id not in early.deleted["requests"]
    report = content_access.run_retention(
        studio, "lab", policy, now=(closed_at + timedelta(days=31)).isoformat()
    )
    assert report is not None and run_id in report.deleted["requests"]
    for kind in (admission.RUNS, admission.RESULTS, admission.PINS):
        assert studio.get(kind, run_id, "lab", required=False) is None
    assert content_access.retention_proven(studio, "lab", run_id)
    assert {k: list(studio.keys(k, "lab", 10_000)) for k in admission.KEPT} == kept
    assert studio.audit_chain.verify("lab")["status"] == "ok"
    rows = [r for r in requester.get(f"{ROOT}/requests").json() if r.get("run_id") == run_id]
    assert [r["run_status"] for r in rows] == ["retained"]
