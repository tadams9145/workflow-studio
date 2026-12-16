"""Pricing review version 2 with `entra-token` sign-in, through real in-process HTTP.

Every token is signed by the test with synthetic keys, served in-process (lane 7C's
`entra_fixtures`). The Studio starts with no fixture identity: the pack's shipped parts wait
for a release owner, scope comes only from a release owner's grant, and an application sends
only to the workflows it is registered for. The pricing source and extraction are the local
synthetic doubles (lane 9A's mock behind its adapter, lane 9I's broker with the scripted
model), handed to the Studio as its configured broker. No tenant, source or model is reached.
"""

from contextlib import ExitStack

import pytest
from workflow_studio_server import hosted
from workflow_studio_server.entra_token import parse_key_set
from workflow_studio_server.pricing_v2 import admission, real
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests import entra_fixtures as fx
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.test_entra_token_mode import PUBLIC, SETTINGS

ROOT = "/api/pricing-review/v2"
WORKFLOW = "pricing-v2-token"
CORPUS = build_corpus()
PRICE_DIFFERS = CORPUS.cases[27].request  # case 28: SYN-MERCURY
SECOND = CORPUS.cases[7].request  # case 8: SYN-MERCURY
OTHER_DIVISION = CORPUS.cases[36].request  # case 37: SYN-NEPTUNE
MERCURY = "SYN-MERCURY"


def _studio(tmp_path, stack, *, broker):
    ui = tmp_path / "ui"
    ui.mkdir(exist_ok=True)
    (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
    service = Studio(tmp_path / "token.sqlite", fixtures=False)
    stack.callback(service.close)
    app = hosted.create_hosted_app(
        hosted.load_config(SETTINGS),
        service,
        ui_directory=ui,
        worker=False,
        signing_keys=lambda: parse_key_set(fx.key_set(fx.key_pair())),
        attachment_broker=broker,
    )

    def caller(token):
        client = stack.enter_context(PricingClient(app, service, base_url=PUBLIC))
        client.headers["authorization"] = f"Bearer {token}"
        return client

    return service, caller


@pytest.fixture
def studio(tmp_path):
    with ExitStack() as stack:
        yield _studio(tmp_path, stack, broker=real.attachment_broker(real.mock_source()))


def _ok(response):
    assert response.status_code < 300, response.text
    return response.json()


def _approve_shipped_parts(owner):
    for record in _ok(owner.get("/api/catalog")):
        if record["status"] == "draft":
            _ok(owner.post(f"/api/operations/{record['operation']['id']}/approve"))
    for rule in _ok(owner.get("/api/logic/approvals")):
        if rule["status"] != "approved":
            _ok(
                owner.post(
                    f"/api/logic/definitions/{rule['logic_id']}/versions/{rule['version']}/approval",
                    json={"digest": rule["digest"]},
                )
            )


def _grant(owner, subject, *values):
    _ok(owner.put(f"/api/access/scope-grants/pricing-review/{subject}", json={"values": values}))


def _release(analyst, owner):
    _ok(
        analyst.post(
            "/api/workflow-types/pricing-review/workflows",
            params={"version": 2},
            json={"id": WORKFLOW, "name": "Pricing by token", "optional": ["extract", "summarise"]},
        )
    )
    path = f"/api/workflows/{WORKFLOW}/cases"
    panel = _ok(analyst.get(path, params={"revision": 1}))
    state = _ok(analyst.post(f"{path}/test", json={"revision": 1, "cases": panel["cases"]}))
    _ok(
        analyst.post(
            f"{path}/confirm",
            json={
                "revision": 1,
                "results_digest": state["run"]["results_digest"],
                "summary_digest": state["summary"]["digest"],
            },
        )
    )
    release = _ok(analyst.post(f"/api/workflows/{WORKFLOW}/publish", json={"revision": 1}))
    activated = _ok(owner.post(f"/api/releases/{release['id']}/activate"))
    assert activated["status"] == "active"
    return release


def _send(client, request_id, key, workflow_id=WORKFLOW):
    return client.post(
        f"{ROOT}/requests", json={"workflow_id": workflow_id, "request_id": request_id, "key": key}
    )


def _status(client, posted):
    assert posted.status_code == 202, posted.text
    return _ok(client.get(f"{ROOT}/requests/{posted.json()['reference']}"))


def test_people_release_send_review_and_decide_version_2_with_token_sign_in(studio):
    service, caller = studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    requester = caller(fx.person(fx.REQUESTER, "Requester"))
    reviewer = caller(fx.person(fx.REVIEWER, "Reviewer"))

    _approve_shipped_parts(owner)
    release = _release(analyst, owner)
    assert [w["workflow_id"] for w in _ok(requester.get(f"{ROOT}/workflows"))] == [WORKFLOW]

    # No grant, no scope: the request is refused like any other unavailable one.
    refused = _status(requester, _send(requester, PRICE_DIFFERS.acr_id, "token-1"))
    assert refused["state"] == "refused"
    assert refused["code"] == admission.REQUEST_NOT_AVAILABLE

    for person in (fx.REQUESTER, fx.REVIEWER):
        _grant(owner, person, MERCURY)
    admitted = _status(requester, _send(requester, PRICE_DIFFERS.acr_id, "token-2"))
    assert admitted["state"] == "admitted", admitted
    run_id = admitted["run_id"]
    run = service.get(admission.RUNS, run_id, "lab")
    assert run["release"]["release_id"] == release["id"]
    assert run["release"]["workflow_id"] == WORKFLOW

    # Outside the grant: the other division is refused the same way.
    outside = _status(requester, _send(requester, OTHER_DIVISION.acr_id, "token-3"))
    assert outside["state"] == "refused"

    inbox = _ok(reviewer.get(f"{ROOT}/inbox"))
    assert [row["id"] for row in inbox] == [run_id]
    packet = _ok(reviewer.get(f"{ROOT}/runs/{run_id}/packet"))
    assert packet["request"]["request_id"] == PRICE_DIFFERS.acr_id
    files = _ok(reviewer.get(f"{ROOT}/runs/{run_id}/attachments"))
    assert files
    file_path = f"{ROOT}/runs/{run_id}/attachments/{files[0]['attachment_id']}"

    def downloads() -> int:
        reads = admission.content_reads(service, "lab", run_id)
        return sum((r["reader"], r["content"]) == (fx.REVIEWER, "attachment") for r in reads)

    before, total = downloads(), len(admission.content_reads(service, "lab", run_id))
    download = reviewer.get(file_path)
    assert download.status_code == 200 and download.headers["cache-control"] == "no-store"
    assert download.content
    # The download is recorded as the reviewer's read before the bytes are returned.
    assert downloads() == before + 1
    assert len(admission.content_reads(service, "lab", run_id)) == total + 1
    # The requester may not decide their own; the independent reviewer may.
    mine = requester.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert mine.status_code == 403
    decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved", decided.text
    assert _ok(requester.get(f"{ROOT}/runs/{run_id}"))["status"] == "approved"

    # A reviewer whose grant is removed sees nothing of it.
    _ok(owner.delete(f"/api/access/scope-grants/pricing-review/{fx.REVIEWER}"))
    assert _ok(reviewer.get(f"{ROOT}/inbox")) == []
    assert reviewer.get(f"{ROOT}/runs/{run_id}/packet").status_code in (403, 404)
    # Nor may it download the file again, and the refusal records no read.
    total = len(admission.content_reads(service, "lab", run_id))
    refused = reviewer.get(file_path)
    assert refused.status_code in (403, 404) and refused.content != download.content
    assert len(admission.content_reads(service, "lab", run_id)) == total


def test_an_application_sends_only_to_its_registered_workflow_and_reads_only_its_own(studio):
    service, caller = studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    requester = caller(fx.person(fx.REQUESTER, "Requester"))
    _approve_shipped_parts(owner)
    _release(analyst, owner)
    _grant(owner, fx.REQUESTER, MERCURY)
    application = caller(fx.application(fx.CALLER_APP, "WorkflowCaller"))

    unregistered = _send(application, PRICE_DIFFERS.acr_id, "app-1")
    assert unregistered.json()["code"] == "application_not_registered"
    _ok(
        owner.put(
            f"/api/access/applications/{fx.CALLER_APP}",
            json={"display_name": "Synthetic caller", "workflow_ids": ["another-workflow"]},
        )
    )
    elsewhere = _send(application, PRICE_DIFFERS.acr_id, "app-1")
    assert elsewhere.status_code == 403
    assert elsewhere.json()["code"] == "application_workflow_denied"
    assert service.keys(admission.PENDING, "lab", 10) == []

    _ok(
        owner.put(
            f"/api/access/applications/{fx.CALLER_APP}",
            json={"display_name": "Synthetic caller", "workflow_ids": [WORKFLOW]},
        )
    )
    # Registered but not granted scope: refused after it is sent, as any caller would be.
    assert (
        _status(application, _send(application, PRICE_DIFFERS.acr_id, "app-2"))["state"]
        == "refused"
    )
    _grant(owner, fx.CALLER_APP, MERCURY)
    sent = _status(application, _send(application, PRICE_DIFFERS.acr_id, "app-3"))
    assert sent["state"] == "admitted", sent

    # A person's reference is not the application's to read, nor the reverse.
    own = requester.post(
        f"{ROOT}/requests",
        json={"workflow_id": WORKFLOW, "request_id": SECOND.acr_id, "key": "person-1"},
    )
    assert own.status_code == 202, own.text
    theirs = application.get(f"{ROOT}/requests/{own.json()['reference']}")
    assert theirs.status_code == 404 and theirs.json()["code"] == "unavailable"
    # Everything else in version 2 stays a person's.
    for path in (
        f"{ROOT}/requests",
        f"{ROOT}/workflows",
        f"{ROOT}/guideline",
        f"{ROOT}/inbox",
        f"{ROOT}/runs",
        f"{ROOT}/runs/{sent['run_id']}",
        f"{ROOT}/runs/{sent['run_id']}/packet",
        f"{ROOT}/runs/{sent['run_id']}/attachments",
        f"{ROOT}/runs/{sent['run_id']}/result",
    ):
        assert application.get(path).status_code == 403, path
    decided = application.post(f"{ROOT}/runs/{sent['run_id']}/decision", json={"action": "approve"})
    assert decided.status_code == 403


def test_unapproved_shipped_parts_keep_version_2_from_being_released(studio):
    service, caller = studio
    analyst = caller(fx.person(fx.ANALYST, "Analyst"))
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    _grant(owner, fx.REQUESTER, MERCURY)
    _ok(
        analyst.post(
            "/api/workflow-types/pricing-review/workflows",
            params={"version": 2},
            json={"id": WORKFLOW, "name": "Pricing by token", "optional": ["extract", "summarise"]},
        )
    )
    path = f"/api/workflows/{WORKFLOW}/cases"
    # Nothing approved: the cases do not run on the shipped operations.
    early = analyst.get(path, params={"revision": 1})
    assert early.status_code == 422 and early.json()["code"] == "invalid_workflow"
    # The operations approved and the guideline table not: the check refuses to run.
    for record in _ok(owner.get("/api/catalog")):
        if record["status"] == "draft":
            _ok(owner.post(f"/api/operations/{record['operation']['id']}/approve"))
    panel = _ok(analyst.get(path, params={"revision": 1}))
    tested = analyst.post(f"{path}/test", json={"revision": 1, "cases": panel["cases"]})
    assert tested.status_code == 409 and tested.json()["code"] == "rule_unapproved"
    assert analyst.post(f"/api/workflows/{WORKFLOW}/publish", json={"revision": 1}).is_error

    # With no active release, a request is refused before anything is recorded.
    requester = caller(fx.person(fx.REQUESTER, "Requester"))
    assert _ok(requester.get(f"{ROOT}/workflows")) == []
    refused = _send(requester, PRICE_DIFFERS.acr_id, "early-1")
    assert refused.status_code == 409, refused.text
    assert service.keys(admission.PENDING, "lab", 10) == []


def test_without_a_configured_broker_every_version_2_route_refuses_and_records_nothing(
    tmp_path,
):
    with ExitStack() as stack:
        service, caller = _studio(tmp_path, stack, broker=None)
        requester = caller(fx.person(fx.REQUESTER, "Requester"))
        for response in (
            requester.get(f"{ROOT}/workflows"),
            requester.get(f"{ROOT}/requests"),
            _send(requester, PRICE_DIFFERS.acr_id, "none-1"),
        ):
            assert response.status_code == 503, response.text
            assert response.json()["code"] == "pricing_source_unavailable"
        assert service.keys(admission.PENDING, "lab", 10) == []
