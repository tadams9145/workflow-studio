"""Recover pricing reads under current entitlements without changing their original deadlines."""

from contextlib import closing
from datetime import timedelta

import pytest
from workflow_studio_server import (
    callers,
    demo_identities,
    finance,
    freshness,
    guidelines,
    scope_grants,
    type_packs,
)
from workflow_studio_server.pricing_v2 import admission, models, pack, scheduling, source
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_v2_stand_in import WORKFLOW
from studio_tests.test_pricing_application_api import REQUESTS, _ok, _post, _status
from studio_tests.test_pricing_application_api import desk as desk
from studio_tests.test_pricing_durable_work import (
    PERSON,
    REQUEST,
    TEAM,
    Outage,
    later,
    record,
    send,
)
from studio_tests.test_pricing_durable_work import release as release
from studio_tests.test_pricing_durable_work import studio as studio
from studio_tests.test_pricing_v2_api import clients as clients


def _stale(s, worker):
    s.review_policy = freshness.Policy(expires_after_seconds=600, evidence_max_age_seconds=60)
    ref = send(s)
    admission.process_pending(s, TEAM, worker)
    run = s.get(admission.RUNS, record(s, ref)["run_id"], TEAM)
    assert run["status"] == "in_review"
    later(s, 61)
    admission.request_refresh(s, TEAM, run["id"], "reviewer")
    return run


@pytest.mark.parametrize("revoke_reader", [False, True])
def test_recheck_uses_current_reader_even_when_submitter_is_blocked(
    studio, monkeypatch, revoke_reader
):
    worker = admission.real_admitter(studio)
    old = _stale(studio, worker)
    callers.change_block(studio, TEAM, "release-owner", PERSON, True)
    read = worker.source.read
    load = guidelines.load_approved_table
    actors = []

    def changed(operation, **params):
        response = read(operation, **params)
        if operation == source.LINES:
            response.data[0]["requested_price"] = "0.00"
        return response

    def observed(s, team, actor, pin, **kwargs):
        actors.append(actor)
        if revoke_reader:
            callers.change_block(s, TEAM, "release-owner", "reviewer", True)
        return load(s, team, actor, pin, **kwargs)

    monkeypatch.setattr(worker.source, "read", changed)
    monkeypatch.setattr(guidelines, "load_approved_table", observed)
    admission.process_pending(studio, TEAM, worker)
    assert actors == ["reviewer"]
    assert not scheduling.due(studio)
    new = studio.get(admission.RUNS, old["id"], TEAM)
    if revoke_reader:
        assert new == old
    else:
        assert new["submitter"] == PERSON
        assert new["packet"]["digest"] != old["packet"]["digest"]
        assert admission._verified(new)


@pytest.mark.parametrize("revoked", ["blocked", "out_of_scope"])
def test_new_reader_can_take_over_a_delayed_refresh_without_resetting_it(studio, revoked):
    service = Outage(studio, None)
    worker = admission.local_admitter(studio, source=service)
    old = _stale(studio, worker)
    key = f"refresh:{old['id']}"
    service.failed = source.REQUEST
    admission.process_pending(studio, TEAM, worker)
    waiting = studio.get(scheduling.JOBS, key, TEAM)
    assert waiting["waiting"] == "source"
    admission.request_refresh(studio, TEAM, old["id"], PERSON)
    assert studio.get(scheduling.JOBS, key, TEAM) == waiting
    if revoked == "blocked":
        callers.change_block(studio, TEAM, "release-owner", "reviewer", True)
    else:
        scope_grants.change(studio, TEAM, "release-owner", pack.TYPE_ID, "reviewer", [])
    admission.request_refresh(studio, TEAM, old["id"], "analyst")
    assert studio.get(scheduling.JOBS, key, TEAM) == waiting
    admission.request_refresh(studio, TEAM, old["id"], PERSON)
    rebound = studio.get(scheduling.JOBS, key, TEAM)
    assert rebound["reader"] == PERSON
    for field in ("deadline", "not_before", "retries", "generation", "ticket"):
        assert rebound[field] == waiting[field]
    assert not scheduling.due(studio)
    later(studio, 121)
    service.failed = None
    admission.process_pending(studio, TEAM, worker)
    assert studio.get(admission.RUNS, old["id"], TEAM)["source_evidence"]["as_of"] == studio.clock()
    assert not scheduling.due(studio)


def test_rebinding_fences_an_inflight_reader_before_it_can_discard_the_new_job(studio):
    service = Outage(studio, None)
    worker = admission.local_admitter(studio, source=service)
    old = _stale(studio, worker)
    key = f"refresh:{old['id']}"
    read = service.read

    def revoke_during_read(*args, **kwargs):
        data = read(*args, **kwargs)
        callers.change_block(studio, TEAM, "release-owner", "reviewer", True)
        admission.request_refresh(studio, TEAM, old["id"], PERSON)
        return data

    service.read = revoke_during_read
    admission.process_pending(studio, TEAM, worker)
    assert studio.get(admission.RUNS, old["id"], TEAM) == old
    assert scheduling.due(studio) == [(TEAM, key)]
    service.read = read
    admission.process_pending(studio, TEAM, worker)
    assert studio.get(admission.RUNS, old["id"], TEAM)["source_evidence"]["as_of"] == studio.clock()
    assert not scheduling.due(studio)


def test_requester_only_sees_wait_expiry_on_the_timed_out_reference(clients):
    _, login = clients
    requester = login(PERSON)
    s = requester.studio
    s.review_policy = freshness.Policy(expires_after_seconds=60)
    s.pricing_worker = admission.local_admitter(s, source=Outage(s, source.REQUEST))
    response = requester.post(
        REQUESTS,
        json={"workflow_id": WORKFLOW, "request_id": REQUEST, "key": "delayed"},
    )
    ref = _ok(response)["reference"]
    assert _ok(requester.get(f"{REQUESTS}/{ref}"))["state"] == "being_admitted"
    deadline = scheduling.now(s) + timedelta(seconds=60)
    s.clock = lambda: deadline.isoformat()
    admission.process_pending(s, TEAM, s.pricing_worker)
    status = _ok(requester.get(f"{REQUESTS}/{ref}"))
    assert status["state"] == "refused" and status["code"] == "source_wait_expired"
    assert "expired" in status["message"]
    models.RequestStatus.model_validate(status)
    (sent,) = _ok(requester.get(REQUESTS))
    assert models.SentRequest.model_validate(sent).code == status["code"]
    assert login("reviewer").get(f"{REQUESTS}/{ref}").status_code == 404


def test_wait_expiry_survives_application_recovery_and_status_projection(desk):
    service, _, _, _, _, app, release = desk
    service.pricing_worker = admission.local_admitter(
        service, source=Outage(service, source.REQUEST)
    )
    ref = _post(app, release, "delayed")
    assert record(service, ref)["state"] == "being_admitted"
    late = scheduling.now(service) + timedelta(days=1)
    service.clock = lambda: late.isoformat()
    admission.process_pending(service, TEAM, service.pricing_worker)
    status = _status(app, ref)
    assert status["state"] == "refused" and status["code"] == "source_wait_expired"
    assert _ok(app.get(f"{REQUESTS}/by-key/delayed")) == status
    assert _ok(app.post(f"{REQUESTS}/by-key/delayed/give-up")) == status


@pytest.mark.parametrize("offered", [(), (1,), (2, 3), (1, 2, 3)])
def test_seed_only_current_pricing_divisions_and_preserve_explicit_records(
    tmp_path, monkeypatch, offered
):
    with closing(Studio(tmp_path / "seed.sqlite")) as s:
        demo_identities.seed_demo(s, TEAM)
        scope_grants.change(s, TEAM, "release-owner", pack.TYPE_ID, "reviewer", [])
        packs = tuple(
            p
            for p in type_packs.packs()
            if p.descriptor.id != pack.TYPE_ID or p.descriptor.version in offered
        )
        monkeypatch.setattr(
            type_packs, "_registry", lambda: (packs, {p.descriptor.pin(): p for p in packs})
        )
        admission.seed_local_scopes(s, TEAM)
        assert scope_grants.values_for(s, TEAM, "reviewer", pack.TYPE_ID) == frozenset()
        for subject in (PERSON, "analyst"):
            legacy = s.get("finance_grant", subject, TEAM, required=False)
            expected = {"SYN-MERCURY"} if 2 in offered else set()
            if 1 in offered and legacy and finance.DIVISION in legacy["divisions"]:
                expected.add(finance.DIVISION)
            assert scope_grants.values_for(s, TEAM, subject, pack.TYPE_ID) == (expected or None)
