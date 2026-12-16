"""A read-only observer's view of a pricing v2 run (`06-SPECS.md` section 14, lane 9H).

Everyone with `read` in scope gets the run without content: its steps, their statuses and
times, the version, the route, and who decided and when. A step's time is one the Studio
recorded; a run recorded before step times were kept shows none rather than an invented
one. A shared review link refuses the packet to an observer, who can still read the same
run's outline, and nobody's read of content is recorded for it.
"""

from contextlib import ExitStack
from datetime import datetime

import pytest
from workflow_studio_server import content_access, demo_identities
from workflow_studio_server.api import create_app
from workflow_studio_server.pricing_v2 import admission
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

CORPUS = build_corpus()
ROOT = "/api/pricing-review/v2"
PRICE_DIFFERS = CORPUS.cases[27].request  # case 28: returned to the preparer
CONTENT_KEYS = {"request", "packet", "comparison", "findings", "draft", "evidence", "inputs"}


@pytest.fixture
def observed(tmp_path, monkeypatch):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "v2-observer.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        active_release(monkeypatch, pin_of(installed_table()))
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        clients = {s: login(s) for s in ("requester", "reviewer", "analyst", "release-owner")}
        posted = clients["requester"].post(
            f"{ROOT}/requests",
            json={"workflow_id": WORKFLOW, "request_id": PRICE_DIFFERS.acr_id, "key": "obs-1"},
        )
        assert posted.status_code == 202, posted.text
        status = clients["requester"].get(f"{ROOT}/requests/{posted.json()['reference']}")
        yield studio, clients, status.json()["run_id"]


def _moment(value: str) -> datetime:
    return datetime.fromisoformat(value)


def test_each_done_step_shows_the_time_the_studio_recorded(observed):
    studio, clients, run_id = observed
    run = studio.get(admission.RUNS, run_id, "lab")
    outline = clients["analyst"].get(f"{ROOT}/runs/{run_id}")
    assert outline.status_code == 200, outline.text
    body = outline.json()
    assert not CONTENT_KEYS & set(body)
    steps = {step["id"]: step for step in body["steps"]}
    done = [s for s in steps.values() if s["status"] not in ("waiting", "skipped")]
    assert len(done) >= 7 and all(step.get("time") for step in done), steps
    assert all(not s.get("time") for s in steps.values() if s["status"] in ("waiting", "skipped"))
    # Each time is a recorded one: acceptance, a call's answer, or the execution's end.
    assert steps["request"]["time"] == run["created_at"]
    for step in ("read-request", "read-context"):
        recorded = [r["at"] for r in run["receipts"] if r.get("step") == step]
        assert recorded and steps[step]["time"] == max(recorded)
    assert steps["check"]["time"] == steps["in-flight"]["time"] == run["executed_at"]
    if "extract" in steps and not any(r.get("step") == "extract" for r in run["receipts"]):
        assert steps["extract"]["time"] == run["executed_at"]
    for step in done:
        assert _moment(run["created_at"]) <= _moment(step["time"]) <= _moment(studio.clock())

    packet = clients["reviewer"].get(f"{ROOT}/runs/{run_id}/packet").json()
    decided = clients["reviewer"].post(
        f"{ROOT}/runs/{run_id}/decision",
        json={
            "action": "return",
            "reason": "The synthetic price needs correcting.",
            "not_raiser_confirmed": True,
            "packet_digest": packet["digest"],
        },
    )
    assert decided.status_code == 200, decided.text
    after = {s["id"]: s for s in clients["analyst"].get(f"{ROOT}/runs/{run_id}").json()["steps"]}
    decision = studio.get(admission.RUNS, run_id, "lab")["decision"]
    assert after["review"]["time"] == decision["at"]
    assert after["save"]["status"] == "skipped" and not after["save"].get("time")


def test_a_run_recorded_before_step_times_shows_none_it_did_not_record(observed):
    studio, clients, run_id = observed
    run = studio.get(admission.RUNS, run_id, "lab")
    historical = {
        **run,
        "receipts": [
            {k: v for k, v in r.items() if k not in ("at", "step")} for r in run["receipts"]
        ],
    }
    historical.pop("executed_at")
    studio.put(admission.RUNS, run_id, "lab", historical)
    steps = {s["id"]: s for s in clients["analyst"].get(f"{ROOT}/runs/{run_id}").json()["steps"]}
    assert steps["request"]["time"] == run["created_at"]
    for step in ("read-request", "read-context", "in-flight", "check", "extract", "summarise"):
        if step in steps:
            assert not steps[step].get("time"), step


def test_an_observer_on_a_shared_review_link_gets_the_outline_and_no_content(observed):
    studio, clients, run_id = observed
    reads_before = content_access.reads_of(studio, "lab", run_id)
    packet = clients["analyst"].get(f"{ROOT}/runs/{run_id}/packet")
    assert (packet.status_code, packet.json()["code"]) == (403, "content_not_permitted")
    outline = clients["analyst"].get(f"{ROOT}/runs/{run_id}")
    assert outline.status_code == 200 and not CONTENT_KEYS & set(outline.json())
    assert outline.json()["content"]["visible"] is False
    # No read of content is recorded for the observer, and it can decide nothing.
    assert content_access.reads_of(studio, "lab", run_id) == reads_before
    refused = clients["analyst"].post(
        f"{ROOT}/runs/{run_id}/decision",
        json={"action": "approve", "not_raiser_confirmed": True},
    )
    assert refused.status_code == 403
    # The requester and the reviewer still open the packet itself.
    for role in ("requester", "reviewer"):
        opened = clients[role].get(f"{ROOT}/runs/{run_id}/packet")
        assert opened.status_code == 200, (role, opened.text)
        assert opened.json()["request"]["request_id"] == PRICE_DIFFERS.acr_id
    readers = {(r["reader"], r["content"]) for r in content_access.reads_of(studio, "lab", run_id)}
    assert ("requester", "packet") in readers and ("reviewer", "packet") in readers
    assert not {r for r in readers if r[0] == "analyst"}


def test_an_unavailable_run_says_nothing_more_on_either_route(observed):
    _, clients, _ = observed
    for missing in ("pr2-00000000000000000000000000000000", "not-a-run"):
        outline = clients["analyst"].get(f"{ROOT}/runs/{missing}")
        packet = clients["analyst"].get(f"{ROOT}/runs/{missing}/packet")
        assert (outline.status_code, outline.json()["code"]) == (404, "unavailable")
        assert (packet.status_code, packet.json()["code"]) == (404, "unavailable")
        assert outline.json()["message"] == packet.json()["message"]
