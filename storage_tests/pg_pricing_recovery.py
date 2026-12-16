"""Pricing admission, takeover and timers on the disposable PostgreSQL storage stage."""

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from time import monotonic

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import demo_identities, freshness
from workflow_studio_server.api import create_app
from workflow_studio_server.pricing_v2 import admission, operations, scheduling
from workflow_studio_server.pricing_v2.broker import DirectExtractionBroker, InProcessPricingBroker
from workflow_studio_server.row_auth import as_ring
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store.postgres import PostgresStore
from workflow_studio_server.worker import Writer

from storage_tests.pg_contract import ADMIN_URL, KEY, database, url  # noqa: F401
from studio_tests.security_fixtures import enroll_test_principal
from studio_tests.test_pricing_v2_release_journey import DOCUMENT_CASE, ROOT, WORKFLOW, _release

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="STUDIO_TEST_DATABASE_URL is not set")
START = datetime(2026, 12, 1, 12, tzinfo=UTC)
REQUESTS = f"{ROOT}/requests"
BY_KEY = f"{REQUESTS}/by-key/pg-pricing"


@pytest.fixture
def open_desk(tmp_path, url):  # noqa: F811
    @contextmanager
    def opened(when=START):
        with ExitStack() as stack:
            store = PostgresStore(url, key=as_ring(KEY), anchor_file=tmp_path / "anchors.sqlite")
            studio = Studio(store, key_provider=lambda: KEY)
            stack.callback(studio.close)
            studio.clock = when.isoformat
            app = create_app(studio)
            assert studio.pricing_worker is not None
            writer = Writer(studio)
            stack.callback(writer.release)

            def login(subject):
                # Plain ASGI clients leave all work queued until the explicit writer turn.
                client = stack.enter_context(TestClient(app))
                enroll_test_principal(client, subject)
                client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
                return client

            yield studio, login, writer

    return opened


def _drain(writer):
    """Run bounded writer turns without HTTP traffic, including the asynchronous pricing slot."""
    end = monotonic() + 30
    while monotonic() < end:
        writer.wake.clear()
        more = writer.step()
        if not writer.pricing.available(monotonic()):
            writer.wake.wait(min(1, max(0, end - monotonic())))
        elif not more:
            return
    pytest.fail("The pricing writer did not become idle")


def _submit(studio, login):
    demo_identities.seed_demo(studio, "lab")
    release, _ = _release(studio, login)
    requester = login("requester")
    body = {
        "workflow_id": WORKFLOW,
        "release_id": release,
        "request_id": DOCUMENT_CASE.acr_id,
        "key": "pg-pricing",
    }
    posted = requester.post(REQUESTS, json=body)
    assert posted.status_code == 202, posted.text
    ref = posted.json()["reference"]
    pending = requester.get(BY_KEY).json()
    assert pending["reference"] == ref and pending["state"] == "being_admitted"
    assert pending["release_id"] == release and pending["request_id"] == body["request_id"]
    assert scheduling.queued(studio) == 1 and not studio.keys(admission.RUNS, "lab")
    job = studio.get(scheduling.JOBS, f"admission:{ref}", "lab")
    assert job["epoch"] == 0
    return body, ref, job


def _approve(studio, login, body, ref, run_id):
    requester, reviewer = login("requester"), login("reviewer")
    status = requester.get(BY_KEY).json()
    assert status == requester.get(f"{REQUESTS}/{ref}/status").json()
    assert status["reference"] == ref and status["run_id"] == run_id
    assert status["run_status"] == "in_review" and not status["existing"]
    assert status["release_id"] == body["release_id"]
    path = f"{ROOT}/runs/{run_id}"
    packet = reviewer.get(f"{path}/packet").json()
    assert packet["freshness"]["state"] == "current"
    decision = reviewer.post(
        f"{path}/decision", json={"action": "approve", "packet_digest": packet["digest"]}
    )
    assert decision.status_code == 200, decision.text
    assert decision.json()["status"] == "approved"
    replay = requester.post(REQUESTS, json=body)
    assert replay.status_code == 202 and replay.json()["reference"] == ref
    approved = requester.get(BY_KEY).json()
    assert approved == {**status, "run_status": "approved", "packet_digest": packet["digest"]}
    saved = requester.get(f"{REQUESTS}/{ref}/result", params={"release_id": body["release_id"]})
    assert saved.status_code == 200 and saved.json() == decision.json()["result"]
    assert studio.keys(admission.PENDING, "lab") == [ref]
    for kind in (admission.RUNS, admission.PINS, admission.RESULTS):
        assert studio.keys(kind, "lab") == [run_id]
    assert scheduling.queued(studio) == 0
    for kind in (scheduling.RESERVATIONS, scheduling.DUE, scheduling.DEADLINES, operations.OUTPUTS):
        assert not studio.keys(kind, "lab")


def test_pricing_202_survives_restart_without_another_request(open_desk):
    with open_desk() as (studio, login, _):
        body, ref, job = _submit(studio, login)
    with open_desk() as (resumed, login, writer):
        assert resumed.get(admission.PENDING, ref, "lab")["state"] == "being_admitted"
        assert scheduling.due(resumed) == [("lab", f"admission:{ref}")]
        _drain(writer)
        assert resumed.get(admission.PENDING, ref, "lab")["run_id"] == job["run_id"]
        _approve(resumed, login, body, ref, job["run_id"])


def test_pricing_takeover_reuses_private_review_and_fences_late_settlement(open_desk, monkeypatch):
    with open_desk() as (prior, login, _):
        body, ref, job = _submit(prior, login)
        key, run_id = f"admission:{ref}", job["run_id"]
        review = prior.pricing_worker._review
        published = {}

        with open_desk() as (successor, login, writer):
            assert not successor.store.lease.held

            def handoff(team, run):
                # The last broker reply is back, but the prior owner has not published yet.
                done, pin = review(team, run)
                held = successor.get(scheduling.JOBS, key, team)
                assert held["epoch"] == 1 and held["run_id"] == run_id
                private = successor.get(scheduling.RESERVATIONS, held["reservation"], team)
                assert private["job"] == key and private["run"]["id"] == run_id
                assert successor.keys(operations.OUTPUTS, team)
                assert successor.get(admission.PENDING, ref, team)["state"] == "being_admitted"
                for kind in (admission.RUNS, admission.PINS, admission.RESULTS):
                    assert not successor.keys(kind, team)
                assert not successor.store.acquire_lease()
                prior.store.release_lease()
                _drain(writer)
                assert successor.store.lease.held and not scheduling.due(successor)
                assert successor.get(scheduling.JOBS, key, team) == held

                def repeated(*_):
                    pytest.fail("Takeover repeated a completed synthetic broker operation")

                successor.clock = scheduling.instant(held["until"]).isoformat
                with monkeypatch.context() as patch:
                    patch.setattr(InProcessPricingBroker, "invoke", repeated)
                    patch.setattr(DirectExtractionBroker, "invoke", repeated)
                    _drain(writer)
                assert successor.get(scheduling.JOBS, key, team)["epoch"] == 2
                assert successor.get(admission.RUNS, run_id, team) == {
                    **done,
                    "executed_at": held["until"],
                }
                assert successor.get(admission.PINS, run_id, team) == pin
                assert not successor.keys(scheduling.RESERVATIONS, team)
                for kind, identity in (
                    (admission.RUNS, run_id),
                    (admission.PINS, run_id),
                    (admission.PENDING, ref),
                    (scheduling.JOBS, key),
                ):
                    published[kind, identity] = successor.store.signed(kind, identity, team)
                return done, pin

            monkeypatch.setattr(prior.pricing_worker, "_review", handoff)
            assert not admission.process_job(prior, "lab", key, prior.pricing_worker)
            assert published
            for (kind, identity), evidence in published.items():
                assert successor.store.signed(kind, identity, "lab") == evidence
            _approve(successor, login, body, ref, run_id)


def test_pending_deadline_drains_on_restart_before_broker_dispatch(open_desk):
    with open_desk() as (studio, login, _):
        _, ref, job = _submit(studio, login)
    with open_desk(scheduling.instant(job["deadline"])) as (resumed, login, writer):
        _drain(writer)
        closed = resumed.get(admission.PENDING, ref, "lab")
        assert closed["state"] == "refused" and closed["closed"]["reason"] == "source_wait_expired"
        assert resumed.get(scheduling.JOBS, f"admission:{ref}", "lab")["epoch"] == 0
        assert scheduling.queued(resumed) == 0
        for kind in (admission.RUNS, admission.RESULTS, scheduling.DUE, scheduling.DEADLINES):
            assert not resumed.keys(kind, "lab")
        status = login("requester").get(BY_KEY).json()
        assert status["reference"] == ref and status["code"] == "source_wait_expired"


def test_pricing_refresh_requested_before_restart_completes_without_another_open(open_desk):
    later = START + timedelta(seconds=61)
    with open_desk() as (studio, login, writer):
        studio.review_policy = freshness.Policy(evidence_max_age_seconds=60)
        body, ref, job = _submit(studio, login)
        _drain(writer)
        run_id = job["run_id"]
        studio.clock = later.isoformat
        stale = login("reviewer").get(f"{ROOT}/runs/{run_id}/packet").json()
        assert stale["freshness"]["state"] == "reading_again"
        assert scheduling.due(studio) == [("lab", f"refresh:{run_id}")]
    with open_desk(later) as (resumed, login, writer):
        resumed.review_policy = freshness.Policy(evidence_max_age_seconds=60)
        _drain(writer)
        run = resumed.get(admission.RUNS, run_id, "lab")
        assert run["source_evidence"]["as_of"] == later.isoformat()
        assert run["packet"]["digest"] == stale["digest"]
        assert not scheduling.due(resumed)
        _approve(resumed, login, body, ref, run_id)
