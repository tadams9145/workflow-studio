"""Pricing review version 2 in the synthetic sandbox's header sign-in, through real HTTP.

The platform headers are set by the test, standing in for the platform's sign-in, as in
`test_pricing_hosted.py`. Nobody grants scope in this mode; everyone holds the one fixed
synthetic division. Nothing here proves a live tenant or deployment.
"""

import hashlib
from contextlib import ExitStack

import pytest
from workflow_studio_server import entra, hosted
from workflow_studio_server.pricing_v2 import admission
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.test_pricing_hosted import (
    ANALYST,
    OWNER,
    PUBLIC,
    REQUESTER,
    REVIEWER,
    principal,
)

ROOT = "/api/pricing-review/v2"
RULE_OWNER = "4a4a4a4a-2222-4333-8444-555566667777"
CORPUS = build_corpus()
PRICE_DIFFERS = CORPUS.cases[27].request  # case 28: one price proposal, SYN-MERCURY
OTHER_DIVISION = CORPUS.cases[36].request  # case 37: SYN-NEPTUNE


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    with ExitStack() as stack:
        ui = tmp_path / "ui"
        ui.mkdir()
        (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
        service = Studio(tmp_path / "sandbox.sqlite")
        stack.callback(service.close)
        config = hosted.load_config(
            {
                "STUDIO_SIGN_IN_MODE": "entra",
                "STUDIO_LISTEN_HOST": "0.0.0.0",
                "STUDIO_PORT": "8000",
                "STUDIO_PUBLIC_BASE_URL": PUBLIC,
            }
        )
        app = hosted.create_hosted_app(config, service, ui_directory=ui, worker=False)

        def sign_in(oid, *roles):
            client = stack.enter_context(PricingClient(app, service, base_url=PUBLIC))
            client.headers.update(principal(oid, *roles))
            session = client.get("/api/session")
            assert session.status_code == 200, session.text
            client.headers["x-studio-csrf"] = session.json()["csrf"]
            return client

        yield service, app, sign_in, monkeypatch


def _submit(client, request_id, key):
    posted = client.post(
        f"{ROOT}/requests", json={"workflow_id": WORKFLOW, "request_id": request_id, "key": key}
    )
    assert posted.status_code == 202, posted.text
    return client.get(f"{ROOT}/requests/{posted.json()['reference']}").json()


def test_a_header_signed_in_journey_admits_reviews_downloads_and_decides(sandbox):
    service, _, sign_in, monkeypatch = sandbox
    requester = sign_in(REQUESTER, "Requester")
    reviewer = sign_in(REVIEWER, "Reviewer")
    analyst = sign_in(ANALYST, "Analyst")
    active_release(monkeypatch, pin_of(installed_table()))

    status = _submit(requester, PRICE_DIFFERS.acr_id, "sandbox-1")
    assert status["state"] == "admitted"
    run_id = status["run_id"]
    assert [row["id"] for row in reviewer.get(f"{ROOT}/inbox").json()] == [run_id]
    packet = reviewer.get(f"{ROOT}/runs/{run_id}/packet").json()
    assert packet["route"]["id"] == "return-to-preparer"
    assert packet["evidence"]["synthetic"] is True

    files = reviewer.get(f"{ROOT}/runs/{run_id}/attachments").json()
    got = reviewer.get(f"{ROOT}/runs/{run_id}/attachments/{files[0]['attachment_id']}")
    assert got.status_code == 200
    assert hashlib.sha256(got.content).hexdigest() == files[0]["bytes_digest"]
    assert analyst.get(f"{ROOT}/runs/{run_id}/packet").json()["code"] == "content_not_permitted"
    readers = {r["reader"] for r in admission.content_reads(service, entra.TEAM, run_id)}
    assert readers == {REVIEWER}

    # The submitter cannot decide; an independent reviewer can.
    assert (
        requester.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"}).status_code
        == 403
    )
    decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"


def test_header_sign_in_grants_no_scope_and_holds_only_the_fixed_division(sandbox):
    service, app, sign_in, monkeypatch = sandbox
    active_release(monkeypatch)
    requester = sign_in(REQUESTER, "Requester")
    paths = {getattr(route, "path", "") for route in app.routes}
    assert not any(path.startswith("/api/access/scope-grants") for path in paths)
    refused = _submit(requester, OTHER_DIVISION.acr_id, "outside")
    assert (refused["state"], refused["code"]) == ("refused", "request_not_available")
    assert not service.items("scope_grant", entra.TEAM)


def test_a_real_release_in_header_sign_in_admits_and_an_independent_reviewer_decides(sandbox):
    """No stand-in: people signed in by platform headers build, release and use version 2."""
    service, _, sign_in, _ = sandbox
    analyst = sign_in(ANALYST, "Analyst")
    owner = sign_in(OWNER, "ReleaseOwner")
    requester = sign_in(REQUESTER, "Requester")
    reviewer = sign_in(REVIEWER, "Reviewer")
    workflow = "pricing-v2-sandbox"
    created = analyst.post(
        "/api/workflow-types/pricing-review/workflows",
        params={"version": 2},
        json={"id": workflow, "name": "Sandbox pricing desk", "optional": ["extract", "summarise"]},
    )
    assert created.status_code == 201, created.text
    path = f"/api/workflows/{workflow}/cases"
    panel = analyst.get(path, params={"revision": 1}).json()
    state = analyst.post(f"{path}/test", json={"revision": 1, "cases": panel["cases"]}).json()
    assert all(result["passed"] for result in state["run"]["results"]), state["run"]
    confirmed = analyst.post(
        f"{path}/confirm",
        json={
            "revision": 1,
            "results_digest": state["run"]["results_digest"],
            "summary_digest": state["summary"]["digest"],
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    release = analyst.post(f"/api/workflows/{workflow}/publish", json={"revision": 1}).json()
    assert analyst.post(f"/api/releases/{release['id']}/activate").status_code == 403
    activated = owner.post(f"/api/releases/{release['id']}/activate")
    assert activated.status_code == 200, activated.text

    offered = requester.get(f"{ROOT}/workflows").json()
    assert [item["workflow_id"] for item in offered] == [workflow]
    posted = requester.post(
        f"{ROOT}/requests",
        json={"workflow_id": workflow, "request_id": PRICE_DIFFERS.acr_id, "key": "sandbox-real"},
    )
    assert posted.status_code == 202, posted.text
    status = requester.get(f"{ROOT}/requests/{posted.json()['reference']}").json()
    assert status["state"] == "admitted", status
    run = service.get(admission.RUNS, status["run_id"], entra.TEAM)
    assert run["release"]["release_id"] == release["id"]
    files = reviewer.get(f"{ROOT}/runs/{status['run_id']}/attachments").json()
    got = reviewer.get(f"{ROOT}/runs/{status['run_id']}/attachments/{files[0]['attachment_id']}")
    assert hashlib.sha256(got.content).hexdigest() == files[0]["bytes_digest"]
    assert (
        requester.post(
            f"{ROOT}/runs/{status['run_id']}/decision", json={"action": "approve"}
        ).status_code
        == 403
    )
    decided = reviewer.post(f"{ROOT}/runs/{status['run_id']}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"
