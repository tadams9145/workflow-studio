"""Version 2's routes through the real application, its sessions and its principal check."""

from contextlib import ExitStack

import pytest
from workflow_studio_server import demo_identities
from workflow_studio_server.api import create_app
from workflow_studio_server.interfaces.access import declared_right
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

CORPUS = build_corpus()
ROOT = "/api/pricing-review/v2"


@pytest.fixture
def clients(tmp_path, monkeypatch):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "v2-api.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        app = create_app(studio)
        # The normal governance steps: a rule owner publishes the table, a release owner
        # approves it. Nothing else is seeded or bound by hand.
        # The pack's shipped table, installed and approved by two people at seeding.
        active_release(monkeypatch, pin_of(installed_table()))

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        yield app, login


def test_every_version_2_route_declares_its_right(clients):
    app, _ = clients
    routes = [r for r in app.routes if getattr(r, "path", "").startswith(ROOT)]
    assert len(routes) == 17
    declared = {
        (method, r.path): declared_right(r.openapi_extra) for r in routes for method in r.methods
    }
    assert declared == {
        ("GET", f"{ROOT}/guideline"): "read",
        ("GET", f"{ROOT}/workflows"): "read",
        ("GET", f"{ROOT}/inbox"): "read",
        ("POST", f"{ROOT}/requests"): "submit",
        ("GET", f"{ROOT}/requests"): "read",
        ("GET", f"{ROOT}/requests/{{reference}}"): "read",
        ("GET", f"{ROOT}/requests/{{reference}}/status"): "read",
        ("GET", f"{ROOT}/requests/{{reference}}/result"): "read",
        ("GET", f"{ROOT}/requests/by-key/{{key}}"): "read",
        ("POST", f"{ROOT}/requests/by-key/{{key}}/give-up"): "submit",
        ("GET", f"{ROOT}/runs"): "read",
        ("GET", f"{ROOT}/runs/{{run_id}}"): "read",
        ("GET", f"{ROOT}/runs/{{run_id}}/packet"): "read",
        ("GET", f"{ROOT}/runs/{{run_id}}/result"): "read",
        ("POST", f"{ROOT}/runs/{{run_id}}/decision"): "review",
        ("GET", f"{ROOT}/runs/{{run_id}}/attachments"): "read",
        ("GET", f"{ROOT}/runs/{{run_id}}/attachments/{{attachment_id}}"): "read",
    }


def test_first_v2_read_preserves_existing_finance_access_and_scope_revocation(clients):
    _, login = clients
    owner, requester, reviewer = (
        login("release-owner"),
        login("requester"),
        login("reviewer"),
    )
    assert requester.get("/api/finance/policy").status_code == 200
    assert owner.delete("/api/access/scope-grants/pricing-review/reviewer").status_code == 200
    assert reviewer.get("/api/finance/policy").status_code == 403

    assert requester.get(f"{ROOT}/workflows").status_code == 200

    assert requester.get("/api/finance/policy").status_code == 200
    assert reviewer.get("/api/finance/policy").status_code == 403
    grants = owner.get("/api/access/scope-grants").json()
    assert all(row["subject"] != "reviewer" for row in grants)


def test_a_caller_lists_only_what_it_sent(clients):
    _, login = clients
    requester, developer = login("requester"), login("developer")
    first = CORPUS.cases[7].request.acr_id
    requester.post(
        f"{ROOT}/requests", json={"workflow_id": WORKFLOW, "request_id": first, "key": "mine-1"}
    )
    developer.post(
        f"{ROOT}/requests", json={"workflow_id": WORKFLOW, "request_id": first, "key": "theirs-1"}
    )
    mine = requester.get(f"{ROOT}/requests").json()
    assert [(row["request_id"], row["state"], row["run_status"]) for row in mine] == [
        (first, "admitted", "in_review")
    ]
    theirs = developer.get(f"{ROOT}/requests").json()
    assert [row["state"] for row in theirs] == ["refused"]
    assert {row["reference"] for row in mine}.isdisjoint(row["reference"] for row in theirs)


def test_a_request_is_admitted_reviewed_and_saved(clients):
    _, login = clients
    requester, reviewer = login("requester"), login("reviewer")
    eighth = CORPUS.cases[7].request.acr_id  # case 8: eligible
    answer = requester.post(
        f"{ROOT}/requests", json={"workflow_id": WORKFLOW, "request_id": eighth, "key": "k-1"}
    )
    assert answer.status_code == 202 and answer.json()["state"] == "being_admitted"
    status = requester.get(f"{ROOT}/requests/{answer.json()['reference']}").json()
    assert status["state"] == "admitted"
    run_id = status["run_id"]
    assert [row["id"] for row in reviewer.get(f"{ROOT}/inbox").json()] == [run_id]
    assert requester.get(f"{ROOT}/inbox").status_code == 403
    packet = reviewer.get(f"{ROOT}/runs/{run_id}/packet").json()
    assert packet["route"]["id"] == "standard-review"
    assert packet["comparison"][0]["source"]["requested_price"] == "160.00"
    decided = reviewer.post(f"{ROOT}/runs/{run_id}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"
    assert requester.get(f"{ROOT}/runs/{run_id}").json()["status"] == "approved"
    assert reviewer.get(f"{ROOT}/inbox").json() == []


def test_rights_are_checked_before_anything_is_recorded(clients):
    _, login = clients
    analyst, requester = login("analyst"), login("requester")
    refused = analyst.post(
        f"{ROOT}/requests", json={"workflow_id": WORKFLOW, "request_id": "SYN-X", "key": "k"}
    )
    assert refused.status_code == 403
    fake = requester.post(f"{ROOT}/runs/pr2-x/decision", json={"action": "approve"})
    assert fake.status_code == 403 and fake.json()["code"] == "permission_denied"


def test_the_two_refusals_look_the_same(clients):
    _, login = clients
    requester = login("requester")
    answers = []
    for request_id in (CORPUS.cases[36].request.acr_id, "SYN-ACR-MISSING"):
        posted = requester.post(
            f"{ROOT}/requests",
            json={"workflow_id": WORKFLOW, "request_id": request_id, "key": request_id},
        )
        assert posted.status_code == 202
        status = requester.get(f"{ROOT}/requests/{posted.json()['reference']}").json()
        answers.append({k: v for k, v in status.items() if k != "reference"})
    assert (
        answers[0]
        == answers[1]
        == {
            "state": "refused",
            "code": "request_not_available",
            "message": "This request is not available.",
        }
    )


def test_the_guideline_is_shown_to_readers(clients):
    _, login = clients
    view = login("analyst").get(f"{ROOT}/guideline").json()
    assert view["provenance"] == "synthetic-provisional"
    assert {rule["class"] for rule in view["rules"]} == {"source", "ai-assisted"}
    # The fixture publishes and approves version 1 of the table.
    assert view["table"] == {"id": "pricing-v2-guidelines", "version": 1, "approved": True}
