"""A refused synthetic pricing decision is evidence about one case and one side."""

import pytest
from workflow_studio_server import case_execution, type_cases
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.pricing_v2 import admission, case_runner

from studio_tests.test_certified_journey import TEAM
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab
from studio_tests.test_compare_with_active import (
    BASE,
    COMPARE,
    WORKFLOW,
    _activate,
    _compare,
    _start,
)
from studio_tests.test_type_cases_api import confirmation

PRIVATE = "SYNTHETIC-PRIVATE-MARKER"


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("side", ["active", "draft"])
def test_private_refusal_preserves_the_other_side_and_only_public_observations(
    lab, monkeypatch, version, side
):
    release, _, body = _activate(lab, version)
    evidence = lab.studio.get(type_cases.EVIDENCE, release, TEAM)
    # The second case has a recorded rule finding. Exercise a real independence
    # refusal on only one side without changing the starting source observation.
    target = 2 if side == "active" else len(body["cases"]) + 2
    runs = []
    original = case_runner.run_review

    def private_packet(*args, **kwargs):
        result = original(*args, **kwargs)
        runs.append(result)
        if len(runs) == target:
            packet = result.packet
            packet["request"].update(raiser_directory_id=case_execution.REVIEWER, notes=PRIVATE)
            packet["notes"] = [PRIVATE]
            packet["findings"][0]["internal_note"] = PRIVATE
            packet["digest"] = digest({k: v for k, v in packet.items() if k != "digest"})
        return result

    monkeypatch.setattr(case_runner, "run_review", private_packet)
    report = _compare(lab, body)
    assert len(runs) == 2 * len(body["cases"])
    assert PRIVATE not in str(report) and case_execution.REVIEWER not in str(report)
    assert "raiser_directory_id" not in str(report) and "extracted" not in str(report)
    assert lab.studio.get(type_cases.EVIDENCE, release, TEAM) == evidence
    assert lab.studio.keys(admission.RESULTS, TEAM) == []
    assert lab.studio.keys(admission.RUNS, TEAM) == []
    unchanged, changed, returned = report["cases"]
    assert unchanged["comparable"] and not unchanged["changes"]
    assert returned["comparable"] and returned["draft"]["outcome"] == "returned"
    assert not changed["comparable"] and changed["reason"] == "reviewer_not_independent"
    assert changed["first_difference"] == "review"
    assert set(changed["changes"]) == {"steps", "decision", "refusal"}
    blocked = changed[side]
    approved = changed["draft" if side == "active" else "active"]
    assert blocked["blocked"] == "reviewer_not_independent"
    assert blocked["outcome"] is None and blocked["business"] is None
    assert not blocked["origins"] and set(blocked["metadata"]) == {"as_of"}
    assert blocked["steps"][:-1] == approved["steps"][:-2]
    assert blocked["steps"][-1] == {"node_id": "review", "status": "blocked"}
    assert blocked["source_digest"] and blocked["source_digest"] == approved["source_digest"]
    line = approved["findings"][0]["lines"][0]
    assert changed["facts"][line]["requested_price"]
    assert blocked["findings"] == approved["findings"] and blocked["findings"]
    assert blocked["observed"] == approved["observed"]
    assert blocked["approval_level"] == approved["approval_level"] == "senior"
    assert blocked["passed_draft"] is False and blocked["passed_submitted"] is False
    assert approved["outcome"] == "approved" and approved["business"]
    assert approved["passed_draft"] and approved["passed_submitted"]


def test_different_refusal_codes_on_the_same_step_are_a_review_difference(lab, monkeypatch):
    _, _, body = _activate(lab, 3)
    decide = admission.decide
    calls = 0

    def refuse(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Denied("reviewer_not_independent", PRIVATE, 403)
        if calls == len(body["cases"]) + 2:
            raise Denied("raiser_confirmation_required", PRIVATE, 409)
        return decide(*args, **kwargs)

    monkeypatch.setattr(admission, "decide", refuse)
    row = _compare(lab, body)["cases"][1]
    assert PRIVATE not in str(row)
    assert row["active"]["blocked"] == "reviewer_not_independent"
    assert row["draft"]["blocked"] == "raiser_confirmation_required"
    assert row["active"]["steps"] == row["draft"]["steps"]
    assert row["first_difference"] == "review"
    assert row["changes"] == ["refusal"]


def test_a_refusal_does_not_hide_an_earlier_routing_change(lab, monkeypatch):
    _, _, body = _activate(lab)
    original = case_runner.run_review
    calls = 0

    def stricter_route(*args, **kwargs):
        nonlocal calls
        result = original(*args, **kwargs)
        calls += 1
        if calls == len(body["cases"]) + 2:
            packet = result.packet
            packet["request"]["raiser_directory_id"] = case_execution.REVIEWER
            packet["route"]["id"] = "return-to-preparer"
            packet["outcome"] = "insufficient"
            packet["approval_level"] = "standard"
            packet["digest"] = digest({k: v for k, v in packet.items() if k != "digest"})
        return result

    monkeypatch.setattr(case_runner, "run_review", stricter_route)
    row = _compare(lab, body)["cases"][1]
    assert row["first_difference"] == "check"
    assert {"route", "approval_level", "refusal", "decision"} <= set(row["changes"])
    assert row["draft"]["steps"][-1] == {"node_id": "review", "status": "blocked"}


@pytest.mark.parametrize("version", [2, 3])
def test_refused_private_rehearsals_never_qualify_or_activate(lab, monkeypatch, version):
    _, body = _start(lab, version)
    analyst = lab["analyst"]
    with monkeypatch.context() as patch:
        patch.setattr(admission, "_independence", lambda *_: "not_independent")
        tested = analyst.post(f"{BASE}/cases/test", json=body)
        assert tested.status_code == 200, tested.text
        state = tested.json()
        assert not state["can_confirm"] and not state["ready"]
        for result in state["run"]["results"]:
            assert not result["passed"] and result["actual_outcome"] is None
            assert "reviewer_not_independent" in str(result["failures"])
            assert result["steps"][-1] == {"node_id": "review", "status": "blocked"}
        confirm = analyst.post(f"{BASE}/cases/confirm", json=confirmation(state))
        assert (confirm.status_code, confirm.json()["code"]) == (409, "type_cases_failing")
        assert lab.publish(WORKFLOW, 1).json()["code"] == "type_cases_required"

    state = analyst.post(f"{BASE}/cases/test", json=body).json()
    assert analyst.post(f"{BASE}/cases/confirm", json=confirmation(state)).status_code == 200
    release = lab.publish(WORKFLOW, 1).json()["id"]
    frozen = lab.studio.get(type_cases.EVIDENCE, release, TEAM)
    monkeypatch.setattr(admission, "_independence", lambda *_: "not_independent")
    refused = lab.activate(release)
    assert (refused.status_code, refused.json()["code"]) == (409, "type_cases_failing")
    assert lab.studio.get(type_cases.EVIDENCE, release, TEAM) == frozen
    for kind in ("activation_replay", "activation_replay_index", "activation_cases"):
        assert not lab.studio.keys(kind, TEAM)
    assert lab.studio.get("release_governance", release, TEAM)["status"] == "published"


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("permission_denied", 403),
        ("integrity_failed", 409),
        ("unavailable", 503),
        ("reviewer_not_independent", 503),
    ],
)
def test_other_errors_are_not_reported_as_case_refusals(lab, monkeypatch, code, status):
    _, _, body = _activate(lab)

    def unavailable(*args, **kwargs):
        raise Denied(code, "Synthetic error.", status)

    monkeypatch.setattr(admission, "decide", unavailable)
    response = lab["analyst"].post(COMPARE, json=body)
    assert (response.status_code, response.json()["code"]) == (status, code)


def test_an_outer_refusal_still_blocks_the_entire_comparison(lab, monkeypatch):
    _, _, body = _activate(lab)

    def refuse(*args, **kwargs):
        raise Denied("reviewer_not_independent", "Synthetic denial.", 403)

    monkeypatch.setattr(case_runner, "_frozen_table", refuse)
    response = lab["analyst"].post(COMPARE, json=body)
    assert (response.status_code, response.json()["code"]) == (403, "reviewer_not_independent")


def test_a_post_commit_failure_cannot_turn_an_approval_into_a_refusal(lab, monkeypatch):
    _, _, body = _activate(lab)
    decide = admission.decide

    def committed(*args, **kwargs):
        decide(*args, **kwargs)
        raise Denied("reviewer_not_independent", "Synthetic denial after commit.", 403)

    monkeypatch.setattr(admission, "decide", committed)
    response = lab["analyst"].post(COMPARE, json=body)
    assert (response.status_code, response.json()["code"]) == (409, "case_result_invalid")
