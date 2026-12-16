"""Pricing review version 2 end to end on a real release, through the normal APIs.

No stand-in: an analyst creates a version 2 workflow, its cases run through the installed
case runner, it is published, and an independent release owner activates it. Only then
does version 2 admission take a request. The shared submission routes refuse the release,
the 43 cases run on it, and a suspension stops new work while a replay keeps its answer.
"""

import json
from contextlib import ExitStack

import pytest
from workflow_studio_server import demo_identities, scope_grants
from workflow_studio_server.api import create_app
from workflow_studio_server.broker.attachments import ScriptedAttachmentModel
from workflow_studio_server.model_adapter import Reply
from workflow_studio_server.pricing_v2 import admission, cases
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic import answer_key_bytes
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

KEY = json.loads(answer_key_bytes())
CORPUS = build_corpus()
ROOT = "/api/pricing-review/v2"
WORKFLOW = "pricing-v2-desk"
DOCUMENT_CASE = CORPUS.cases[27].request  # case 28: one price proposal that differs


@pytest.fixture
def lab(tmp_path):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "v2-release.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        yield studio, login


def _release(studio, login):
    analyst, owner = login("analyst"), login("release-owner")
    created = analyst.post(
        "/api/workflow-types/pricing-review/workflows",
        params={"version": 2},
        json={"id": WORKFLOW, "name": "Pricing desk", "optional": ["extract", "summarise"]},
    )
    assert created.status_code == 201, created.text
    assert created.json()["spec"]["certified_type"]["version"] == 2
    path = f"/api/workflows/{WORKFLOW}/cases"
    panel = analyst.get(path, params={"revision": 1}).json()
    tested = analyst.post(f"{path}/test", json={"revision": 1, "cases": panel["cases"]})
    assert tested.status_code == 200, tested.text
    state = tested.json()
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
    published = analyst.post(f"/api/workflows/{WORKFLOW}/publish", json={"revision": 1})
    assert published.status_code == 200, published.text
    release_id = published.json()["id"]
    # Even with the activation right, the analyst who built and confirmed it cannot activate.
    studio.grant("lab", "analyst", "activate", actor="grant_admin")
    assert analyst.post(f"/api/releases/{release_id}/activate").status_code == 403
    activated = owner.post(f"/api/releases/{release_id}/activate")
    assert activated.status_code == 200, activated.text
    return release_id, owner


def test_nothing_is_admitted_before_activation(lab):
    studio, login = lab
    analyst, requester = login("analyst"), login("requester")
    created = analyst.post(
        "/api/workflow-types/pricing-review/workflows",
        params={"version": 2},
        json={"id": WORKFLOW, "name": "Pricing desk", "optional": []},
    )
    assert created.status_code == 201, created.text
    refused = requester.post(
        f"{ROOT}/requests",
        json={"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": "early"},
    )
    assert refused.status_code == 409 and refused.json()["code"] == "release_inactive"
    assert studio.items(admission.PENDING, "lab") == []


def test_a_real_release_admits_reviews_and_saves(lab):
    studio, login = lab
    release_id, owner = _release(studio, login)
    requester, reviewer = login("requester"), login("reviewer")
    offered = requester.get(f"{ROOT}/workflows").json()
    assert [(w["workflow_id"], w["release_id"]) for w in offered] == [(WORKFLOW, release_id)]
    assert offered[0]["guideline"] == pin_of(installed_table())

    posted = requester.post(
        f"{ROOT}/requests",
        json={"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": "real-1"},
    )
    assert posted.status_code == 202, posted.text
    status = requester.get(f"{ROOT}/requests/{posted.json()['reference']}").json()
    assert status["state"] == "admitted", status
    run = studio.get(admission.RUNS, status["run_id"], "lab")
    assert run["release"]["release_id"] == release_id
    assert run["release"]["guideline"] == pin_of(installed_table())
    assert run["release"]["nodes"] == ["extract", "summarise"]

    packet = reviewer.get(f"{ROOT}/runs/{status['run_id']}/packet").json()
    assert packet["route"]["id"] == "return-to-preparer"
    assert packet["draft"] is not None and packet["draft"]["label"] == "AI draft"
    files = reviewer.get(f"{ROOT}/runs/{status['run_id']}/attachments").json()
    download = reviewer.get(
        f"{ROOT}/runs/{status['run_id']}/attachments/{files[0]['attachment_id']}"
    )
    assert download.status_code == 200
    assert (
        requester.post(
            f"{ROOT}/runs/{status['run_id']}/decision", json={"action": "approve"}
        ).status_code
        == 403
    )
    decided = reviewer.post(f"{ROOT}/runs/{status['run_id']}/decision", json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"


def test_the_requester_can_retrieve_only_a_saved_result_on_the_pinned_release(lab):
    studio, login = lab
    release_id, _ = _release(studio, login)
    requester, reviewer, analyst = login("requester"), login("reviewer"), login("analyst")
    body = {
        "workflow_id": WORKFLOW,
        "request_id": DOCUMENT_CASE.acr_id,
        "key": "pinned-result",
        "release_id": release_id,
    }
    wrong_release = "rel_" + "0" * 24
    assert (
        requester.post(f"{ROOT}/requests", json={**body, "release_id": wrong_release}).status_code
        == 409
    )
    reference = requester.post(f"{ROOT}/requests", json=body).json()["reference"]
    status = requester.get(f"{ROOT}/requests/{reference}").json()
    path = f"{ROOT}/runs/{status['run_id']}"
    assert requester.get(f"{path}/result", params={"release_id": release_id}).status_code == 409
    decision = reviewer.post(f"{path}/decision", json={"action": "approve"}).json()
    assert requester.get(f"{path}/result", params={"release_id": wrong_release}).status_code == 409
    denied = analyst.get(f"{path}/result", params={"release_id": release_id})
    assert denied.status_code == 403 and denied.json()["code"] == "content_not_permitted"
    saved = requester.get(f"{path}/result", params={"release_id": release_id})
    assert saved.status_code == 200 and saved.json() == decision["result"]
    assert "draft" not in saved.json()
    assert any(
        row["reader"] == "requester" and row["content"] == "result"
        for row in admission.content_reads(studio, "lab", status["run_id"])
    )
    scope_grants.change(studio, "lab", "release-owner", "pricing-review", "requester", [])
    denied = requester.get(f"{path}/result", params={"release_id": release_id})
    assert denied.status_code == 403 and denied.json()["code"] == "content_not_permitted"


def test_return_requires_a_reason_and_produces_no_result(lab):
    studio, login = lab
    release_id, _ = _release(studio, login)
    requester, reviewer = login("requester"), login("reviewer")
    body = {"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": "returned"}
    reference = requester.post(f"{ROOT}/requests", json=body).json()["reference"]
    status = requester.get(f"{ROOT}/requests/{reference}").json()
    path = f"{ROOT}/runs/{status['run_id']}"
    for body in ({"action": "return"}, {"action": "return", "reason": "   "}):
        assert reviewer.post(f"{path}/decision", json=body).status_code == 422
    reason = "Check the stated price against the document."
    returned = reviewer.post(f"{path}/decision", json={"action": "return", "reason": reason})
    assert returned.status_code == 200 and returned.json()["result"] is None
    sent = requester.get(f"{ROOT}/requests").json()
    assert [(row["run_status"], row["reason"]) for row in sent] == [("returned", reason)]
    assert requester.get(f"{path}/result", params={"release_id": release_id}).status_code == 409
    assert studio.items(admission.RESULTS, "lab") == []


def test_a_scripted_extraction_refusal_keeps_real_admission_in_review(lab, monkeypatch):
    studio, login = lab
    _release(studio, login)
    requester, reviewer = login("requester"), login("reviewer")
    monkeypatch.setattr(
        ScriptedAttachmentModel, "invoke", lambda *_: Reply("refused", None, "scripted", "scripted")
    )
    sent = requester.post(
        f"{ROOT}/requests",
        json={"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": "refused-model"},
    )
    status = requester.get(f"{ROOT}/requests/{sent.json()['reference']}").json()
    packet = reviewer.get(f"{ROOT}/runs/{status['run_id']}/packet").json()
    assert packet["run"]["status"] == "in_review"
    assert any("The model declined to read the documents" in note for note in packet["notes"])
    assert all(row["status"] == "not-verified" for row in packet["comparison"])
    assert studio.items(admission.RESULTS, "lab") == []


@pytest.mark.parametrize("route", ["/api/submissions", "/api/runs"])
def test_the_shared_routes_refuse_a_version_2_release_and_write_nothing(lab, route):
    studio, login = lab
    release_id, _ = _release(studio, login)
    requester = login("requester")
    before = {kind: len(studio.items(kind, "lab", -1)) for kind in ("run", "request", "result")}
    refused = requester.post(
        route,
        json={
            "release_id": release_id,
            "inputs": {"request_id": DOCUMENT_CASE.acr_id},
            "idempotency_key": "generic-1",
        },
    )
    assert refused.status_code == 409 and refused.json()["code"] == "pricing_v2_admission_only"
    after = {kind: len(studio.items(kind, "lab", -1)) for kind in ("run", "request", "result")}
    assert after == before
    typed = requester.post(
        f"/api/releases/{release_id}/requests",
        json={"form": {"request_id": DOCUMENT_CASE.acr_id}, "idempotency_key": "typed-key-1"},
    )
    assert typed.status_code == 409 and typed.json()["code"] == "pricing_v2_admission_only"


def test_suspension_stops_new_work_and_a_replay_keeps_its_reference(lab):
    studio, login = lab
    release_id, owner = _release(studio, login)
    requester = login("requester")
    body = {"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": "kept"}
    first = requester.post(f"{ROOT}/requests", json=body).json()
    assert owner.post(f"/api/releases/{release_id}/quarantine").status_code == 200
    again = requester.post(f"{ROOT}/requests", json=body)
    assert again.status_code == 202 and again.json()["reference"] == first["reference"]
    refused = requester.post(f"{ROOT}/requests", json={**body, "key": "new"})
    assert refused.status_code == 409 and refused.json()["code"] == "release_inactive"
    assert requester.get(f"{ROOT}/workflows").json() == []


def test_all_43_cases_give_the_keys_answer_on_the_activated_release(lab):
    studio, login = lab
    _release(studio, login)
    results = cases.judge(cases.run_release(studio, "lab", "release-owner", WORKFLOW), KEY)
    assert len(results) == 43
    assert [(r.ordinal, r.expected, r.observed) for r in results if not r.passed] == []
