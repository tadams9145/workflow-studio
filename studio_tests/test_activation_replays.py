"""Activation receipts belong to individual successful activation events."""

from workflow_studio_server import type_cases

from studio_tests.test_certified_journey import TEAM
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab
from studio_tests.test_type_cases_api import release


def _history(lab, key, suffix=""):
    response = lab["release-owner"].get(f"/api/releases/{key}/activation-replays{suffix}")
    assert response.status_code == 200, response.text
    return response.json()


def test_submission_never_becomes_a_replay_and_restore_appends_a_new_receipt(lab):
    frozen = release(lab)
    key = frozen["id"]
    submission = lab.studio.get(type_cases.EVIDENCE, key, TEAM)
    assert _history(lab, key)["receipts"] == []
    assert lab.activate(key).status_code == 200
    first = _history(lab, key)
    assert first["legacy_totals"] is None
    assert len(first["receipts"]) == 1
    receipt = first["receipts"][0]
    assert receipt["release_digest"] == frozen["digest"]
    assert receipt["cases_digest"] == submission["run"]["cases_digest"]
    assert receipt["submission_digest"] == submission["run"]["results_digest"]
    assert receipt["passed"] == receipt["total"] == len(receipt["results"]) == 3
    assert receipt["ran_by"] == "release-owner"
    assert all(row["passed"] and row["steps"] for row in receipt["results"])
    assert lab.activate(key).status_code == 200
    assert _history(lab, key) == first
    for step in ("quarantine", "restore", "activate"):
        assert lab["release-owner"].post(f"/api/releases/{key}/{step}").status_code == 200
    both = _history(lab, key)["receipts"]
    assert [r["sequence"] for r in both] == [2, 1]
    assert both[1] == receipt
    assert _history(lab, key, "?before=2")["receipts"] == [receipt]
    assert lab.studio.get(type_cases.EVIDENCE, key, TEAM) == submission


def test_legacy_totals_remain_totals_and_are_preserved_on_first_new_activation(lab):
    frozen = release(lab)
    key = frozen["id"]
    legacy = {
        "release_id": key,
        "release_digest": frozen["digest"],
        "passed": 3,
        "total": 3,
        "ran_by": "release-owner",
        "ran_at": "2026-01-01T00:00:00Z",
        "rerun": True,
    }
    lab.studio.put("activation_cases", key, TEAM, legacy)
    old = _history(lab, key)
    assert old["legacy_totals"] == legacy and old["receipts"] == []
    assert lab.activate(key).status_code == 200
    current = _history(lab, key)
    assert current["legacy_totals"] == legacy and len(current["receipts"]) == 1


def test_partial_activation_run_cannot_claim_all_cases_passed(lab, monkeypatch):
    key = release(lab)["id"]
    original = type_cases.run_cases
    monkeypatch.setattr(type_cases, "run_cases", lambda *args: original(*args)[:1])
    refused = lab.activate(key)
    assert (refused.status_code, refused.json().get("code")) == (409, "type_cases_failing")
    assert _history(lab, key)["receipts"] == []
    assert lab.studio.get("activation_cases", key, TEAM, required=False) is None


def test_a_passing_flag_cannot_hide_a_mismatched_observation(lab, monkeypatch):
    key = release(lab)["id"]
    original = type_cases.run_cases

    def inconsistent(*args):
        results = original(*args)
        results[0].observed["queue"] = "not-the-expected-queue"
        return results

    monkeypatch.setattr(type_cases, "run_cases", inconsistent)
    refused = lab.activate(key)
    assert (refused.status_code, refused.json().get("code")) == (409, "type_cases_failing")
    assert _history(lab, key)["receipts"] == []


def test_a_blocked_replay_cannot_be_recorded_as_a_success(lab, monkeypatch):
    key = release(lab)["id"]
    original = type_cases.run_cases

    def inconsistent(*args):
        results = original(*args)
        results[0].status = "blocked"
        return results

    monkeypatch.setattr(type_cases, "run_cases", inconsistent)
    refused = lab.activate(key)
    assert (refused.status_code, refused.json().get("code")) == (409, "type_cases_failing")
    assert _history(lab, key)["receipts"] == []


def test_replay_fails_closed_when_the_frozen_submission_no_longer_matches(lab):
    key = release(lab)["id"]
    assert lab.activate(key).status_code == 200
    frozen = lab.studio.get(type_cases.EVIDENCE, key, TEAM)
    frozen["cases"][0]["expected"]["queue"] = "a different expectation"
    lab.studio.put(type_cases.EVIDENCE, key, TEAM, frozen)
    response = lab["analyst"].get(f"/api/releases/{key}/activation-replays")
    assert (response.status_code, response.json().get("code")) == (409, "integrity_failed")


def test_a_failed_governance_write_cannot_leave_a_receipt(lab, monkeypatch):
    from workflow_studio_server import recording
    from workflow_studio_server.contracts import Denied

    key = release(lab)["id"]
    original = recording.change

    def fail_activation(service, team, actor, action, *args, **kwargs):
        if service is lab.studio and action == "activate":
            raise Denied("test_unavailable", "Synthetic activation interruption.", 409)
        return original(service, team, actor, action, *args, **kwargs)

    monkeypatch.setattr(recording, "change", fail_activation)
    assert lab.activate(key).status_code == 409
    assert _history(lab, key)["receipts"] == []
    assert lab.studio.get("activation_cases", key, TEAM, required=False) is None


def _reactivate(lab, key):
    for step in ("quarantine", "restore", "activate"):
        assert lab["release-owner"].post(f"/api/releases/{key}/{step}").status_code == 200


def _integrity_refusal(lab, key):
    response = lab["release-owner"].get(f"/api/releases/{key}/activation-replays")
    assert (response.status_code, response.json().get("code")) == (409, "integrity_failed")


def test_missing_index_cannot_disguise_new_receipts_as_legacy_totals(lab):
    key = release(lab)["id"]
    assert lab.activate(key).status_code == 200
    _reactivate(lab, key)
    assert len(_history(lab, key)["receipts"]) == 2
    with lab.studio.store.write() as tx:
        tx.delete("activation_replay_index", key, TEAM)
    _integrity_refusal(lab, key)
    assert lab.studio.audit_chain.verify(TEAM)["status"] == "integrity_failed"


def test_each_replay_binds_to_its_own_activation_even_with_an_identical_clock(lab, monkeypatch):
    from workflow_studio_server import recording

    key = release(lab)["id"]
    instant = lab.studio.clock()
    monkeypatch.setattr(lab.studio, "clock", lambda: instant)
    assert lab.activate(key).status_code == 200
    _reactivate(lab, key)
    assert lab.studio.audit_chain.verify(TEAM)["status"] == "ok"
    store = lab.studio.store
    receipts = _history(lab, key)["receipts"]
    assert [row["sequence"] for row in receipts] == [2, 1]
    first, _, one = store.signed("activation_replay", f"{key}@1", TEAM)
    _, _, two = store.signed("activation_replay", f"{key}@2", TEAM)
    assert 0 < one < two
    for number in (one, two):
        event = lab.studio.get("security_audit", recording.entry_id(number), TEAM)
        assert event["action"] == "activate" and event["target"] == key
        assert {c["kind"] for c in event["changes"]} >= {
            "release_governance",
            "activation_replay",
            "activation_replay_index",
        }
    with store.write() as tx:
        tx.put("activation_replay", f"{key}@1", TEAM, first, sequence=two)
    _integrity_refusal(lab, key)
    assert lab.studio.audit_chain.verify(TEAM)["status"] == "integrity_failed"


def test_missing_new_history_cannot_disguise_the_last_aggregate_as_legacy(lab):
    key = release(lab)["id"]
    assert lab.activate(key).status_code == 200
    with lab.studio.store.write() as tx:
        tx.delete("activation_replay_index", key, TEAM)
        tx.delete("activation_replay", f"{key}@1", TEAM)
    _integrity_refusal(lab, key)


def test_a_signed_but_changed_activation_event_invalidates_its_replay(lab):
    from workflow_studio_server import recording

    key = release(lab)["id"]
    assert lab.activate(key).status_code == 200
    event = next(
        event
        for event in lab.studio.items("security_audit", TEAM)
        if event["action"] == "activate" and event["target"] == key
    )
    event["actor"] = "another-release-owner"
    lab.studio.put("security_audit", recording.entry_id(event["sequence"]), TEAM, event)
    _integrity_refusal(lab, key)
