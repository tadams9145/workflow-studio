"""Pricing review version 2 decisions follow the shared version life cycle (06-SPECS s9, BU-10).

A suspended version takes no decision. A version retired while active lets waiting requests be
decided within its window; one retired while suspended does not. The check is made in the
decision's own write, so nothing is recorded when it refuses, and a legitimate decision still
saves its result. Synthetic data only.
"""

import pytest
from workflow_studio_server.pricing_v2 import admission, packet

from studio_tests.test_pricing_v2_release_journey import DOCUMENT_CASE, ROOT, WORKFLOW, _release
from studio_tests.test_pricing_v2_release_journey import lab as lab


def _waiting(studio, login, key):
    release_id, owner = _release(studio, login)
    requester, reviewer = login("requester"), login("reviewer")
    body = {"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": key}
    reference = requester.post(f"{ROOT}/requests", json=body).json()["reference"]
    run_id = requester.get(f"{ROOT}/requests/{reference}").json()["run_id"]
    assert studio.get(admission.RUNS, run_id, "lab")["status"] == "in_review"
    return release_id, owner, reviewer, run_id


def _nothing_recorded(studio, run_id, status="in_review"):
    run = studio.get(admission.RUNS, run_id, "lab")
    assert run["status"] == status and not run.get("decision")
    if status == "closed":
        # BU-10: retiring a suspended version closes the reviews waiting on it, at once.
        assert run["closed"]["reason"] == "release_retired"
    assert studio.get(admission.RESULTS, run_id, "lab", required=False) is None
    decisions = [
        e
        for e in studio.audit_chain.entries("lab")
        if e["action"] in ("review_decision", "save_result")
    ]
    assert [e for e in decisions if e["target"] == run_id] == []


def test_a_suspended_version_takes_no_decision_until_it_is_active_again(lab):
    studio, login = lab
    release_id, owner, reviewer, run_id = _waiting(studio, login, "suspended")
    assert owner.post(f"/api/releases/{release_id}/quarantine").status_code == 200
    refused = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert (refused.status_code, refused.json()["code"]) == (409, "release_inactive")
    _nothing_recorded(studio, run_id)

    assert owner.post(f"/api/releases/{release_id}/restore").status_code == 200
    assert owner.post(f"/api/releases/{release_id}/activate").status_code == 200
    decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"
    assert studio.get(admission.RESULTS, run_id, "lab") is not None


def test_a_version_retired_while_active_still_takes_decisions_in_its_window(lab):
    studio, login = lab
    release_id, owner, reviewer, run_id = _waiting(studio, login, "retired-active")
    assert owner.post(f"/api/releases/{release_id}/retire").status_code == 200
    decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"
    assert studio.get(admission.RESULTS, run_id, "lab") is not None


def test_a_version_retired_while_suspended_takes_no_decision(lab):
    studio, login = lab
    release_id, owner, reviewer, run_id = _waiting(studio, login, "retired-suspended")
    assert owner.post(f"/api/releases/{release_id}/quarantine").status_code == 200
    assert owner.post(f"/api/releases/{release_id}/retire").status_code == 200
    for action in ({"action": "approve"}, {"action": "return", "reason": "Synthetic reason."}):
        refused = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json=action)
        assert (refused.status_code, refused.json()["code"]) == (409, "release_retired")
    _nothing_recorded(studio, run_id, status="closed")


def test_the_life_cycle_is_checked_in_the_decision_s_own_write(lab, monkeypatch):
    """A suspension that lands after the early checks still stops the commit."""
    studio, login = lab
    release_id, _, reviewer, run_id = _waiting(studio, login, "late-suspension")
    real = packet.saved_result

    def suspend_then_save(built):
        studio.quarantine("lab", release_id, actor="release-owner")
        return real(built)

    monkeypatch.setattr(packet, "saved_result", suspend_then_save)
    refused = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert (refused.status_code, refused.json()["code"]) == (409, "release_inactive")
    _nothing_recorded(studio, run_id)


def test_independence_is_still_checked_first(lab):
    studio, login = lab
    release_id, owner, _, run_id = _waiting(studio, login, "independence")
    assert owner.post(f"/api/releases/{release_id}/quarantine").status_code == 200
    requester = login("requester")
    refused = requester.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert refused.status_code == 403
    _nothing_recorded(studio, run_id)


@pytest.mark.parametrize(
    "action", [{"action": "approve"}, {"action": "return", "reason": "Synthetic."}]
)
def test_an_active_version_decides_as_before(lab, action):
    studio, login = lab
    _, _, reviewer, run_id = _waiting(studio, login, f"active-{action['action']}")
    decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json=action)
    assert decided.status_code == 200
    saved = studio.get(admission.RESULTS, run_id, "lab", required=False)
    assert (saved is not None) == (action["action"] == "approve")
