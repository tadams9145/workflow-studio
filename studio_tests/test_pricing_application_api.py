"""Application pricing reads and recovery through Studio's synthetic token boundary."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import content_access
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.pricing_v2 import admission, real, releases

from studio_tests import entra_fixtures as fx
from studio_tests.security_fixtures import enroll_test_principal
from studio_tests.test_pricing_v2_release_journey import lab as lab
from studio_tests.test_pricing_v2_token_mode import (
    MERCURY,
    OTHER_DIVISION,
    PRICE_DIFFERS,
    ROOT,
    SECOND,
    WORKFLOW,
    _approve_shipped_parts,
    _grant,
    _ok,
    _studio,
)
from studio_tests.test_pricing_v3_service_extraction import _released
from studio_tests.test_version_lifecycle import active, publish
from studio_tests.test_version_lifecycle import s as s

REQUESTS = f"{ROOT}/requests"
REQUEST_ID = PRICE_DIFFERS.acr_id
MISSING = "adm-" + "0" * 32
WRONG_RELEASE = "rel_" + "0" * 24


def _register(owner, subject, *workflows):
    _ok(
        owner.put(
            f"/api/access/applications/{subject}",
            json={"display_name": "Synthetic caller", "workflow_ids": workflows},
        )
    )


@contextmanager
def _desk(tmp_path, version):
    with ExitStack() as stack:
        service, caller = _studio(
            tmp_path, stack, broker=real.attachment_broker(real.mock_source())
        )
        analyst = caller(fx.person(fx.ANALYST, "Analyst"))
        owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
        reviewer = caller(fx.person(fx.REVIEWER, "Reviewer"))
        app = caller(fx.application(fx.CALLER_APP, "WorkflowCaller"))
        _approve_shipped_parts(owner)
        release = _released(analyst, WORKFLOW, version)
        _ok(owner.post(f"/api/releases/{release['id']}/activate"))
        _register(owner, fx.CALLER_APP, WORKFLOW)
        for subject in (fx.CALLER_APP, fx.REVIEWER):
            _grant(owner, subject, MERCURY)
        yield service, caller, analyst, owner, reviewer, app, release


@pytest.fixture
def desk(tmp_path, request):
    with _desk(tmp_path, getattr(request, "param", 2)) as workspace:
        yield workspace


def _body(release, key, source=REQUEST_ID):
    return {
        "workflow_id": release["workflow_id"],
        "request_id": source,
        "key": key,
        "release_id": release["id"],
    }


def _post(app, release, key="first", source=REQUEST_ID):
    response = app.post(REQUESTS, json=_body(release, key, source))
    assert response.status_code == 202, response.text
    return response.json()["reference"]


def _status(app, reference):
    return _ok(app.get(f"{REQUESTS}/{reference}/status"))


def _result(app, reference, release_id):
    return app.get(f"{REQUESTS}/{reference}/result", params={"release_id": release_id})


def _identity(release):
    return {
        "workflow_id": release["workflow_id"],
        "release_id": release["id"],
        "release_digest": release["digest"],
    }


def _eligibility(app, release, workflow_id=None):
    return app.get(
        f"/api/releases/{release['id']}/eligibility",
        params={"workflow_id": workflow_id or release["workflow_id"]},
    )


def _eligibility_answer(release, reason, replacement=None):
    return {
        **_identity(release),
        "eligible": reason == "active",
        "reason": reason,
        "replacement_id": replacement["id"] if replacement else None,
        "replacement_version": replacement["version"] if replacement else None,
    }


def _unavailable(*responses):
    assert all(r.status_code == 404 and r.json()["code"] == "unavailable" for r in responses)
    assert len({r.content for r in responses}) == 1


def _decision(reviewer, run_id, action="approve"):
    body = {"action": action}
    if action == "return":
        body["reason"] = "Synthetic private review comment"
    return _ok(reviewer.post(f"{ROOT}/runs/{run_id}/decision", json=body))["result"]


@pytest.mark.parametrize("desk", [2, 3], indirect=True)
def test_only_the_submitter_can_read_the_narrow_approved_result_and_every_read_is_recorded(desk):
    service, caller, _, owner, reviewer, app, release = desk
    reference = _post(app, release)
    legacy = _ok(app.get(f"{REQUESTS}/{reference}"))
    run_id = legacy["run_id"]
    assert legacy == {
        "state": "admitted",
        "reference": reference,
        "existing": False,
        "run_id": run_id,
    }
    waiting = {
        **legacy,
        **_identity(release),
        "request_id": REQUEST_ID,
        "run_status": "in_review",
        "resubmission": service.get(admission.RUNS, run_id, "lab")["resubmission"],
    }
    assert _status(app, reference) == waiting
    assert _result(app, reference, release["id"]).json()["code"] == "pricing_result_unavailable"
    saved = _decision(reviewer, run_id)
    assert _status(app, reference) == {
        **waiting,
        "run_status": "approved",
        "packet_digest": saved["packet_digest"],
    }
    assert _result(app, reference, WRONG_RELEASE).json()["code"] == "pricing_release_mismatch"
    result = _ok(_result(app, reference, release["id"]))
    assert result == saved
    assert set(result) == {
        "request_id",
        "resubmission",
        "route",
        "approval_level",
        "findings",
        "packet_digest",
    }
    assert result["findings"] and all(
        set(f) == {"rule_version", "label"} for f in result["findings"]
    )
    for path in ("packet", "attachments", "result"):
        assert app.get(f"{ROOT}/runs/{run_id}/{path}").status_code == 403
    assert app.get(f"{ROOT}/inbox").status_code == 403
    assert app.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"}).status_code == 403

    other = caller(fx.application(fx.SMOKE_APP, "WorkflowCaller"))
    _register(owner, fx.SMOKE_APP, WORKFLOW)
    _grant(owner, fx.SMOKE_APP, MERCURY)
    for stranger in (other, reviewer):
        _unavailable(
            stranger.get(f"{REQUESTS}/{reference}/status"),
            stranger.get(f"{REQUESTS}/{MISSING}/status"),
            _result(stranger, reference, release["id"]),
            _result(stranger, MISSING, release["id"]),
        )
    assert _ok(other.get(f"{REQUESTS}/by-key/first")) == {"state": "unrecorded"}
    assert _ok(other.post(f"{REQUESTS}/by-key/first/give-up")) == {"state": "abandoned"}
    assert _ok(app.get(f"{REQUESTS}/by-key/first"))["run_id"] == run_id
    assert [
        (row["reader"], row["content"]) for row in admission.content_reads(service, "lab", run_id)
    ] == [
        (fx.CALLER_APP, "request"),
        (fx.REVIEWER, "result"),  # The decision returned the approved projection.
        (fx.CALLER_APP, "request"),
        (fx.CALLER_APP, "result"),
        (fx.CALLER_APP, "request"),
    ]


def test_lost_acknowledgement_recovers_pending_then_admitted_without_a_second_submit(
    desk, monkeypatch
):
    service, _, _, _, _, app, release = desk
    # Drop the post-response wake, then discard the acknowledgement. No run exists yet.
    key = "recover:original.v1"
    with monkeypatch.context() as stopped:
        stopped.setattr(admission, "process_job", lambda *_: None)
        assert app.post(REQUESTS, json=_body(release, key)).status_code == 202
    assert not service.keys(admission.RUNS, "lab")
    path = f"{REQUESTS}/by-key/{key}"
    pending = _ok(app.get(path))
    reference = pending["reference"]
    assert pending == {
        **_identity(release),
        "state": "being_admitted",
        "request_id": REQUEST_ID,
        "reference": reference,
    }
    assert _ok(app.post(path + "/give-up")) == _status(app, reference) == pending
    assert _result(app, reference, release["id"]).json()["code"] == "pricing_result_unavailable"
    assert [row["content"] for row in content_access.reads_of(service, "lab", reference)] == [
        "request"
    ] * 3
    admission.process_pending(service, "lab", admission.real_admitter(service))
    settled = _ok(app.get(path))
    assert _status(app, reference) == settled == _ok(app.post(path + "/give-up"))
    assert settled["state"] == "admitted" and settled["run_status"] == "in_review"
    assert service.keys(admission.PENDING, "lab") == [reference]
    assert service.keys(admission.RUNS, "lab") == [settled["run_id"]]


def test_only_an_unused_key_can_be_abandoned_and_late_submit_is_fenced(desk):
    service, _, _, _, _, app, release = desk
    for key in ("status", "result", "lost:1", ".", ".."):
        segment = {".": "~1", "..": "~2"}.get(key, key)
        path = f"{REQUESTS}/by-key/{segment}"
        assert _ok(app.get(path)) == {"state": "unrecorded"}
        assert _ok(app.post(path + "/give-up")) == {"state": "abandoned"}
        assert _ok(app.post(path + "/give-up")) == _ok(app.get(path)) == {"state": "abandoned"}
        late = app.post(REQUESTS, json=_body(release, key))
        assert (late.status_code, late.json()["code"]) == (409, "request_abandoned")
    assert not service.keys(admission.PENDING, "lab")
    assert not service.keys(admission.RUNS, "lab")


def test_return_refusal_and_expiry_never_expose_a_packet_or_result(desk):
    service, _, _, _, reviewer, app, release = desk
    reference = _post(app, release)
    status = _status(app, reference)
    assert _decision(reviewer, status["run_id"], "return") is None
    assert _status(app, reference) == {**status, "run_status": "returned"}
    refused = _post(app, release, "refused", OTHER_DIVISION.acr_id)
    assert _status(app, refused) == {
        **_identity(release),
        "reference": refused,
        "state": "refused",
        "request_id": OTHER_DIVISION.acr_id,
        "code": "request_not_available",
    }
    expired = _post(app, release, "expiry", SECOND.acr_id)
    later = datetime.fromisoformat(service.clock()) + timedelta(days=60)
    service.clock = lambda: later.isoformat()
    assert _status(app, expired)["run_status"] == "expired"
    for ref in (reference, refused, expired):
        response = _result(app, ref, release["id"])
        assert (response.status_code, response.json()["code"]) == (
            409,
            "pricing_result_unavailable",
        )
    assert not service.keys(admission.RESULTS, "lab")


def test_scope_workflow_role_or_registration_loss_stops_recovery_and_reads(desk):
    service, caller, _, owner, reviewer, app, release = desk
    reference = _post(app, release)
    run_id = _status(app, reference)["run_id"]
    _decision(reviewer, run_id)
    before = admission.content_reads(service, "lab", run_id)

    def reads():
        return (
            app.get(f"{REQUESTS}/{reference}/status"),
            _result(app, reference, release["id"]),
            app.get(f"{REQUESTS}/by-key/first"),
            app.post(f"{REQUESTS}/by-key/first/give-up"),
        )

    _grant(owner, fx.CALLER_APP, "SYN-NEPTUNE")
    _unavailable(*reads(), app.get(f"{REQUESTS}/{MISSING}/status"))
    _ok(owner.delete(f"/api/access/scope-grants/pricing-review/{fx.CALLER_APP}"))
    _unavailable(*reads(), _eligibility(app, release))
    _grant(owner, fx.CALLER_APP, MERCURY)
    _register(owner, fx.CALLER_APP, "another-workflow")
    _unavailable(*reads(), _eligibility(app, release), app.get(f"{REQUESTS}/{reference}"))
    _register(owner, fx.CALLER_APP, WORKFLOW)
    no_role = caller(fx.application(fx.CALLER_APP, "BrokerCaller"))
    assert _result(no_role, reference, release["id"]).status_code == 403
    _ok(owner.put(f"/api/access/blocks/{fx.CALLER_APP}"))
    assert {r.json()["code"] for r in reads()} == {"caller_blocked"}
    _ok(owner.delete(f"/api/access/blocks/{fx.CALLER_APP}"))
    _ok(owner.delete(f"/api/access/applications/{fx.CALLER_APP}"))
    assert {r.json()["code"] for r in reads()} == {"application_not_registered"}
    assert admission.content_reads(service, "lab", run_id) == before


def test_saved_result_survives_retirement_and_restart_without_a_source(tmp_path):
    with _desk(tmp_path, 2) as (_, _, analyst, owner, reviewer, app, release):
        reference = _post(app, release)
        run_id = _status(app, reference)["run_id"]
        saved = _decision(reviewer, run_id)
        _ok(owner.post(f"/api/releases/{release['id']}/retire"))
        assert _ok(_eligibility(app, release)) == _eligibility_answer(release, "retired")
        assert _post(app, release) == reference
        refused = app.post(REQUESTS, json=_body(release, "new"))
        assert refused.status_code == 409 and refused.json()["code"] == "release_retired"
        assert refused.json()["replacement_id"] is None
        assert refused.json()["replacement_version"] is None
        successor = _successor(analyst, owner)
        assert _ok(app.post(f"{REQUESTS}/by-key/unused/give-up")) == {"state": "abandoned"}
    with ExitStack() as stack:
        service, caller = _studio(tmp_path, stack, broker=None)
        app = caller(fx.application(fx.CALLER_APP, "WorkflowCaller"))
        assert _ok(app.get(f"{REQUESTS}/by-key/first")) == _status(app, reference)
        assert _ok(_result(app, reference, release["id"])) == saved
        assert service.keys(admission.RUNS, "lab") == [run_id]
        assert _ok(app.get(f"{REQUESTS}/by-key/unused")) == {"state": "abandoned"}
        assert _ok(_eligibility(app, successor)) == _eligibility_answer(
            successor, "pricing_source_unavailable"
        )
        assert app.post(REQUESTS, json=_body(successor, "outage")).status_code == 503


def _successor(analyst, owner):
    path = f"/api/workflows/{WORKFLOW}"
    draft = _ok(analyst.get(path))
    spec = {**draft["spec"], "name": "Synthetic successor"}
    revision = _ok(
        analyst.put(f"/api/logic/workflows/{WORKFLOW}", json={"revision": 1, "spec": spec})
    )["revision"]
    panel = _ok(analyst.get(path + "/cases", params={"revision": revision}))
    tested = _ok(
        analyst.post(path + "/cases/test", json={"revision": revision, "cases": panel["cases"]})
    )
    _ok(
        analyst.post(
            path + "/cases/confirm",
            json={
                "revision": revision,
                "results_digest": tested["run"]["results_digest"],
                "summary_digest": tested["summary"]["digest"],
            },
        )
    )
    release = _ok(analyst.post(path + "/publish", json={"revision": revision}))
    _ok(owner.post(f"/api/releases/{release['id']}/activate"))
    return release


def test_active_pin_wins_default_uses_highest_and_dedup_never_retargets_consumption(desk):
    service, _, analyst, owner, reviewer, app, first = desk
    second = _successor(analyst, owner)
    assert (
        releases.resolve(service, "lab", WORKFLOW, release_id=first["id"])["release_id"]
        == first["id"]
    )
    original = _post(app, first)
    assert _ok(_eligibility(app, first)) == _eligibility_answer(first, "active")
    assert _status(app, original)["release_id"] == first["id"]
    newer = _body(second, "latest", SECOND.acr_id)
    del newer["release_id"]
    latest = _ok(app.post(REQUESTS, json=newer))["reference"]
    assert _status(app, latest)["release_id"] == second["id"]
    assert (
        app.post(REQUESTS, json=_body(second, "first")).json()["code"] == "pricing_release_mismatch"
    )

    duplicate = _post(app, second, "another-key")
    status = _status(app, duplicate)
    assert status["existing"] and status["release_id"] == first["id"]
    assert status["release_digest"] == first["digest"]
    saved = _decision(reviewer, status["run_id"])
    for pin in (first, second):
        assert _result(app, duplicate, pin["id"]).json()["code"] == "pricing_release_mismatch"
    assert _ok(_result(app, original, first["id"])) == saved
    _ok(owner.post(f"/api/releases/{first['id']}/quarantine"))
    assert _ok(_eligibility(app, first)) == _eligibility_answer(first, "suspended", second)
    assert _post(app, first) == original
    refused = app.post(REQUESTS, json=_body(first, "suspended"))
    assert refused.status_code == 409 and refused.json()["code"] == "release_inactive"
    assert refused.json()["replacement_id"] == second["id"]
    assert refused.json()["replacement_version"] == second["version"]
    _ok(owner.post(f"/api/releases/{first['id']}/retire"))
    assert _ok(_eligibility(app, first)) == _eligibility_answer(first, "retired", second)
    _unavailable(
        _eligibility(app, first, "unrelated"), _eligibility(app, {**first, "id": WRONG_RELEASE})
    )


def test_generic_release_eligibility_is_bound_to_the_workflow_and_current_rights(s):
    workflow, first = active(s)
    _, second = publish(s, 1, "Synthetic successor")
    with TestClient(create_app(s)) as client:
        enroll_test_principal(client, "author")
        assert _ok(_eligibility(client, first)) == _eligibility_answer(first, "active")
        assert _ok(_eligibility(client, second)) == _eligibility_answer(second, "published", first)
        s.decline("lab", second["id"], actor="publisher", reason="Synthetic private comment")
        assert _ok(_eligibility(client, second)) == _eligibility_answer(second, "declined", first)
        _unavailable(
            _eligibility(client, first, "unrelated"),
            _eligibility(client, {**first, "id": WRONG_RELEASE}),
        )
        s.revoke("lab", "author", "submit", actor="grant_admin")
        _unavailable(_eligibility(client, first))
        assert workflow.id == first["workflow_id"]


def test_inconsistent_keys_or_run_bindings_are_never_disclosed(desk, monkeypatch):
    service, _, _, owner, reviewer, app, release = desk
    reference = _post(app, release)
    run_id = _status(app, reference)["run_id"]
    _decision(reviewer, run_id)
    before = admission.content_reads(service, "lab", run_id)
    get = service.get
    changes = {}

    def read(kind, key, *args, **kwargs):
        row = get(kind, key, *args, **kwargs)
        return {**row, **changes[kind]} if row and kind in changes else row

    monkeypatch.setattr(service, "get", read)
    _grant(owner, fx.CALLER_APP, "*")
    for kind, fields in (
        (admission.PENDING, {"workspace": "another"}),
        (admission.PENDING, {"request_key": "different"}),
        (admission.RUNS, {"request_id": SECOND.acr_id}),
        (admission.RUNS, {"division": "SYN-NEPTUNE"}),
        (admission.RUNS, {"resubmission": 42}),
        (admission.RUNS, {"submitter": fx.SMOKE_APP}),
        (
            admission.RUNS,
            {
                "release": {
                    **get(admission.RUNS, run_id, "lab")["release"],
                    "release_digest": "0" * 64,
                }
            },
        ),
    ):
        changes[kind] = fields
        _unavailable(
            app.get(f"{REQUESTS}/{reference}/status"),
            app.get(f"{REQUESTS}/by-key/first"),
            _result(app, reference, release["id"]),
        )
        changes.clear()
    for fields in ({"packet_digest": "0" * 64}, {"resubmission": True}, {"draft": "private"}):
        changes[admission.RESULTS] = fields
        assert _result(app, reference, release["id"]).status_code == 409
    assert admission.content_reads(service, "lab", run_id) == before
    assert get(admission.SENT, digest({"submitter": fx.CALLER_APP, "key": "first"}), "lab") == {
        "reference": reference
    }


def test_eligibility_reflects_missing_local_pricing_package(lab, monkeypatch):
    from studio_tests.test_pricing_v2_release_journey import _release

    service, login = lab
    release_id, _ = _release(service, login)
    release = service.release("lab", release_id)

    def no_source(*args, **kwargs):
        raise ModuleNotFoundError("Synthetic source is not installed")

    monkeypatch.setattr(admission, "real_admitter", no_source)
    with TestClient(create_app(service)) as client:
        enroll_test_principal(client, "requester")
        client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
        assert _ok(_eligibility(client, release)) == _eligibility_answer(
            release, "pricing_source_unavailable"
        )
        response = client.post(REQUESTS, json=_body(release, "no-source"))
        assert (
            response.status_code == 503 and response.json()["code"] == "pricing_source_unavailable"
        )
    assert not service.keys(admission.SENT, "lab")


def test_local_first_use_recovers_an_unsent_key_and_never_seeds_a_removed_grant(lab):
    service, login = lab
    app, owner = login("requester"), login("release-owner")
    path = f"{REQUESTS}/by-key/never-sent"
    assert _ok(app.get(path)) == {"state": "unrecorded"}
    _ok(owner.delete("/api/access/scope-grants/pricing-review/requester"))
    _unavailable(app.get(path), app.post(path + "/give-up"))
    assert not service.keys(admission.SENT, "lab")


def test_registration_is_checked_against_both_workflows_of_a_business_duplicate(desk):
    _, _, analyst, owner, reviewer, app, first = desk
    other = _released(analyst, "another-workflow", 2)
    _ok(owner.post(f"/api/releases/{other['id']}/activate"))
    original = _post(app, first)
    run_id = _status(app, original)["run_id"]
    _decision(reviewer, run_id)
    _register(owner, fx.CALLER_APP, WORKFLOW, other["workflow_id"])
    wrong = {**_body(other, "wrong-workflow"), "release_id": first["id"]}
    assert app.post(REQUESTS, json=wrong).json()["code"] == "pricing_release_mismatch"
    assert _ok(app.get(f"{REQUESTS}/by-key/wrong-workflow")) == {"state": "unrecorded"}
    duplicate = _post(app, other, "duplicate")
    assert _status(app, duplicate) == {
        **_status(app, original),
        "reference": duplicate,
        "existing": True,
    }
    for workflow in (WORKFLOW, other["workflow_id"]):
        _register(owner, fx.CALLER_APP, workflow)
        _unavailable(
            app.get(f"{REQUESTS}/{duplicate}/status"),
            app.get(f"{REQUESTS}/by-key/duplicate"),
            _result(app, duplicate, other["id"]),
        )


def test_a_held_run_has_a_status_without_a_packet_or_result(desk, monkeypatch):
    _, _, _, _, _, app, release = desk

    def held(*_args, **_kwargs):
        raise Denied("rule_unapproved", "The synthetic guideline is unavailable.", 409)

    monkeypatch.setattr(real.guidelines, "load_approved_table", held)
    reference = _post(app, release)
    status = _status(app, reference)
    assert status["state"] == "admitted" and status["run_status"] == "held"
    assert "packet_digest" not in status and "held_on" not in status
    assert _result(app, reference, release["id"]).json()["code"] == "pricing_result_unavailable"


def test_failed_content_record_prevents_any_content_response(desk, monkeypatch):
    _, _, _, _, reviewer, app, release = desk
    reference = _post(app, release)
    saved = _decision(reviewer, _status(app, reference)["run_id"])

    def failed(*args):
        raise Denied("service_unavailable", "Synthetic access record failure.", 503)

    monkeypatch.setattr(content_access, "record_read", failed)
    for response in (
        app.get(f"{REQUESTS}/{reference}/status"),
        app.get(f"{REQUESTS}/by-key/first"),
        app.post(f"{REQUESTS}/by-key/first/give-up"),
        _result(app, reference, release["id"]),
    ):
        assert response.status_code == 503
        assert REQUEST_ID not in response.text and saved["packet_digest"] not in response.text
