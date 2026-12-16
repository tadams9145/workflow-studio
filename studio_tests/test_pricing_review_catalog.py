"""A released pricing review needs its own installed pack before taking a decision."""

from dataclasses import replace

import pytest
from workflow_studio_server import type_packs
from workflow_studio_server.pricing_v2 import admission, pack, packet
from workflow_studio_server.pricing_v2.operations import receipt_proof

from studio_tests.test_pricing_v2_decision_lifecycle import _nothing_recorded, _waiting
from studio_tests.test_pricing_v2_refresh_lifecycle import _open, _repinned, _untouched
from studio_tests.test_pricing_v2_refresh_lifecycle import world as world
from studio_tests.test_pricing_v2_release_journey import DOCUMENT_CASE, ROOT
from studio_tests.test_pricing_v2_release_journey import lab as lab
from studio_tests.test_pricing_v3_service_extraction import _ok, _released


def _withdraw(patch, version, *, replace_pin=False):
    original = type_packs.get(pack.TYPE_ID, version)
    offered = tuple(p for p in type_packs.packs() if p is not original)
    if replace_pin:
        changed = original.descriptor.model_copy(update={"label": "Different synthetic pack"})
        assert changed.pin() != original.descriptor.pin()
        offered += (replace(original, descriptor=changed),)
    patch.setattr(
        type_packs, "_registry", lambda: (offered, {p.descriptor.pin(): p for p in offered})
    )


@pytest.mark.parametrize("version,replace_pin", [(2, False), (3, False), (2, True)])
def test_missing_or_replaced_review_pack_never_borrows_the_other_versions_approval(
    lab, monkeypatch, version, replace_pin
):
    studio, login = lab
    workflow = f"pricing-catalog-{version}"
    release = _released(login("analyst"), workflow, version)
    _ok(login("release-owner").post(f"/api/releases/{release['id']}/activate"), "activate")
    requester, reviewer = login("requester"), login("reviewer")
    body = {"workflow_id": workflow, "request_id": DOCUMENT_CASE.acr_id, "key": "catalog"}
    reference = _ok(requester.post(f"{ROOT}/requests", json=body), "submit")["reference"]
    run_id = _ok(requester.get(f"{ROOT}/requests/{reference}"), "admit")["run_id"]
    path = f"{ROOT}/runs/{run_id}"
    original = _ok(reviewer.get(f"{path}/packet"), "open")
    approve = {"action": "approve", "packet_digest": original["digest"]}
    with monkeypatch.context() as patch:
        _withdraw(patch, version, replace_pin=replace_pin)
        for decision in (approve, {"action": "return", "reason": "Recheck the request."}):
            refused = reviewer.post(f"{path}/decision", json=decision)
            assert (refused.status_code, refused.json().get("code")) == (
                422,
                "certified_type_unavailable",
            )
            _nothing_recorded(studio, run_id)
        held = _ok(reviewer.get(f"{path}/packet"), "inspect withdrawn version")
        assert held["digest"] == original["digest"]
        assert held["version_refusal"]["code"] == "certified_type_unavailable"
    approved = _ok(reviewer.post(f"{path}/decision", json=approve), "decide on original pin")
    with monkeypatch.context() as patch:
        _withdraw(patch, version)
        saved = requester.get(f"{path}/result", params={"release_id": release["id"]})
        assert _ok(saved, "read saved result") == approved["result"]


def test_a_withdrawn_version_is_not_reread_until_its_own_pack_returns(world, monkeypatch):
    with monkeypatch.context() as patch:
        _withdraw(patch, 2)
        assert _open(world) == 0
        _untouched(world)
        stale = world["reviewer"].get(f"{world['path']}/packet").json()
        assert stale["freshness"]["state"] == "stale"
        assert stale["version_refusal"]["code"] == "certified_type_unavailable"
    assert _open(world) > 0
    _repinned(world)
    fresh = world["reviewer"].get(f"{world['path']}/packet").json()
    assert fresh["version_refusal"] is None
    assert fresh["type"] == world["first"]["type"]


def test_a_withdrawal_during_a_source_reread_keeps_the_original_packet(world, monkeypatch):
    world["state"]["during"] = lambda: _withdraw(monkeypatch, 2)
    assert _open(world) > 0
    _untouched(world)
    assert _open(world) == 0
    _nothing_recorded(world["studio"], world["run_id"])


def test_projection_runs_once_then_rechecks_the_catalog_inside_the_decision(lab, monkeypatch):
    studio, login = lab
    _, _, reviewer, run_id = _waiting(studio, login, "late-withdrawal")
    real = packet.saved_result
    calls = []

    def withdraw_after_projection(built):
        calls.append(built["digest"])
        if len(calls) == 1:
            _withdraw(monkeypatch, 2)
        return real(built)

    monkeypatch.setattr(packet, "saved_result", withdraw_after_projection)
    refused = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert len(calls) == 1
    assert (refused.status_code, refused.json()["code"]) == (422, "certified_type_unavailable")
    _nothing_recorded(studio, run_id)


def test_a_run_cannot_decide_with_another_frozen_release_digest_or_pin(lab):
    studio, login = lab
    _, _, reviewer, run_id = _waiting(studio, login, "mismatched-pin")
    run = studio.get(admission.RUNS, run_id, "lab")
    for wrong in (
        {"release_digest": "a" * 64},
        {"workflow_id": "other-pricing-desk"},
        {"type_pin": type_packs.get(pack.TYPE_ID, 3).descriptor.pin().model_dump()},
    ):
        changed = {**run, "release": {**run["release"], **wrong}}
        changed["receipt_proof"] = receipt_proof(changed)
        assert admission._verified(changed)
        studio.put(admission.RUNS, run_id, "lab", changed)
        refused = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
        assert (refused.status_code, refused.json().get("code")) == (
            409,
            "pricing_release_mismatch",
        )
        _nothing_recorded(studio, run_id)
