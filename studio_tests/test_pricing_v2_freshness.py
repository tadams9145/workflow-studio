"""Age a released pricing packet through its requester and reviewer APIs."""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from workflow_studio_server import demo_identities, freshness
from workflow_studio_server.api import create_app
from workflow_studio_server.broker.pricing_source import AS_OF_HEADER
from workflow_studio_server.broker.source_http import HttpContractSource
from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_server.pricing_v2 import admission, real
from workflow_studio_server.runtime import Studio

from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal
from studio_tests.test_pricing_v2_release_journey import DOCUMENT_CASE, ROOT, WORKFLOW, _release


@pytest.fixture
def journey(tmp_path, monkeypatch):
    start = datetime(2026, 12, 1, 12, tzinfo=UTC)
    time = {"clock": start, "source": start, "price": None}

    class Source(SyntheticPricingSource):
        def _data(self, name, query):
            data = super()._data(name, query)
            if name == "lines" and time["price"]:
                data[0]["requested_price"] = time["price"]
            return data

        def __call__(self, request):
            answer = super().__call__(request)
            answer.headers[AS_OF_HEADER] = time["source"].isoformat()
            return answer

    source = HttpContractSource(
        "http://synthetic-source.invalid", "synthetic", transport=httpx.MockTransport(Source())
    )
    monkeypatch.setattr(real, "mock_source", lambda **_: source)
    with ExitStack() as stack:
        studio = Studio(tmp_path / "pricing-freshness.sqlite")
        stack.callback(studio.close)
        studio.clock = lambda: time["clock"].isoformat()
        studio.review_policy = freshness.Policy(
            expires_after_seconds=600, evidence_max_age_seconds=60
        )
        demo_identities.seed_demo(studio, "lab")
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        release, _ = _release(studio, login)
        requester, reviewer = login("requester"), login("reviewer")
        created = requester.post(
            f"{ROOT}/requests",
            json={
                "workflow_id": WORKFLOW,
                "request_id": DOCUMENT_CASE.acr_id,
                "key": "age-review",
            },
        )
        reference = created.json()["reference"]
        run_id = requester.get(f"{ROOT}/requests/{reference}").json()["run_id"]
        path = f"{ROOT}/runs/{run_id}"
        opened = reviewer.get(f"{path}/packet")
        assert opened.status_code == 200
        yield studio, requester, reviewer, path, release, time, opened.json()


def test_a_pending_review_rejects_both_decisions_until_source_is_fresh(journey):
    studio, requester, reviewer, path, release, time, packet = journey
    time["clock"] += timedelta(seconds=61)
    for action in ("approve", "return"):
        refused = reviewer.post(
            f"{path}/decision",
            json={
                "action": action,
                "reason": "Check the synthetic request.",
            },
        )
        assert refused.status_code == 409 and refused.json()["code"] == "review_evidence_stale"
    for _ in range(2):
        stale = reviewer.get(f"{path}/packet").json()
        assert stale["freshness"]["state"] == "reading_again"
        assert stale["digest"] == packet["digest"]
    assert requester.get(f"{path}/result", params={"release_id": release}).status_code == 409
    assert not studio.items(admission.RESULTS, "lab")

    # A repeated open cannot bypass a failed reread's persisted one-minute backoff.
    time["clock"] += timedelta(seconds=60)
    time["source"] = time["clock"]
    assert reviewer.get(f"{path}/packet").json()["freshness"]["state"] == "reading_again"
    fresh = reviewer.get(f"{path}/packet").json()
    assert fresh["freshness"] == {
        "state": "current",
        "as_of": time["clock"].isoformat(),
        "changes": [],
    }
    assert fresh["digest"] == packet["digest"]
    assert fresh["evidence"]["receipts"] == packet["evidence"]["receipts"]
    approved = reviewer.post(
        f"{path}/decision", json={"action": "approve", "packet_digest": fresh["digest"]}
    )
    assert approved.status_code == 200
    assert (
        requester.get(f"{path}/result", params={"release_id": release}).json()
        == approved.json()["result"]
    )
    assert len(studio.items(admission.RESULTS, "lab")) == 1


def test_a_changed_read_requires_a_decision_on_the_replacement_packet(journey):
    studio, requester, reviewer, path, release, time, old = journey
    time["clock"] += timedelta(seconds=61)
    time["source"] = time["clock"]
    # Exercise the no-draft case with a verified, exhausted budget. With credit
    # left, a changed source now reruns the enabled AI steps on the same run.
    usage = studio.get("model_use", old["run"]["id"], "lab")
    assert usage["calls"] == 2
    studio.broker_client.limits["model_calls_per_run"] = usage["calls"]
    time["price"] = "0.00"
    assert reviewer.get(f"{path}/packet").json()["freshness"]["state"] == "reading_again"
    new = reviewer.get(f"{path}/packet").json()
    assert new["digest"] != old["digest"]
    assert new["freshness"]["state"] == "current"
    assert "Read the request" in new["freshness"]["changes"]
    assert new["findings"] != old["findings"]
    assert new["draft"] is None and any("model budget" in note for note in new["notes"])
    for supplied in ({}, {"packet_digest": old["digest"]}):
        refused = reviewer.post(f"{path}/decision", json={"action": "approve", **supplied})
        assert refused.status_code == 409 and refused.json()["code"] == "review_superseded"
    assert not studio.items(admission.RESULTS, "lab")
    assert requester.get(f"{path}/result", params={"release_id": release}).status_code == 409
    assert (
        reviewer.post(
            f"{path}/decision", json={"action": "approve", "packet_digest": new["digest"]}
        ).status_code
        == 200
    )


def test_a_fresh_watermark_does_not_authorize_receipts_from_other_evidence(journey):
    studio, requester, reviewer, path, release, _, opened = journey
    run_id = opened["run"]["id"]
    run = studio.get(admission.RUNS, run_id, "lab")
    run["receipts"][0]["output_digest"] = "0" * 64
    studio.put(admission.RUNS, run_id, "lab", run)

    refused = reviewer.post(
        f"{path}/decision",
        json={
            "action": "approve",
            "packet_digest": opened["digest"],
        },
    )
    assert refused.status_code == 409 and refused.json()["code"] == "review_evidence_stale"
    assert requester.get(f"{path}/result", params={"release_id": release}).status_code == 409
    assert not studio.items(admission.RESULTS, "lab")


def test_an_expired_review_is_closed_and_reported_to_its_requester(journey):
    studio, requester, reviewer, path, release, time, opened = journey
    time["clock"] += timedelta(seconds=600)
    refused = reviewer.post(f"{path}/decision", json={"action": "approve"})
    assert refused.status_code == 409 and refused.json()["code"] == "review_expired"
    sent = requester.get(f"{ROOT}/requests").json()
    assert sent[0]["run_status"] == "expired"
    assert not any(row["id"] == opened["run"]["id"] for row in reviewer.get(f"{ROOT}/inbox").json())
    assert requester.get(f"{path}/result", params={"release_id": release}).status_code == 409
    assert not studio.items(admission.RESULTS, "lab")
