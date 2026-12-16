"""A pricing v2 freshness reread follows the version life cycle that decisions follow.

The reread exists so a reviewer can decide on current evidence (BU-11, 06-SPECS section 8). A
version that takes no decision (suspended, or retired while suspended) is therefore not read
for, and a suspension that lands while the worker reads stops the commit. A version retired
while active is still read for within its window. Whoever may read the packet asks for the
reread and needs no right of the submitter's. Synthetic data only.
"""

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
def world(tmp_path, monkeypatch):
    start = datetime(2026, 12, 1, 12, tzinfo=UTC)
    state = {"clock": start, "source": start, "price": None, "calls": 0, "during": None}

    class Source(SyntheticPricingSource):
        def _data(self, name, query):
            data = super()._data(name, query)
            if name == "lines" and state["price"]:
                data[0]["requested_price"] = state["price"]
            return data

        def __call__(self, request):
            state["calls"] += 1
            during, state["during"] = state["during"], None
            if during:
                during()  # a change that lands while the worker reads the source
            answer = super().__call__(request)
            answer.headers[AS_OF_HEADER] = state["source"].isoformat()
            return answer

    source = HttpContractSource(
        "http://synthetic-source.invalid", "synthetic", transport=httpx.MockTransport(Source())
    )
    monkeypatch.setattr(real, "mock_source", lambda **_: source)
    with ExitStack() as stack:
        studio = Studio(tmp_path / "pricing-refresh-lifecycle.sqlite")
        stack.callback(studio.close)
        studio.clock = lambda: state["clock"].isoformat()
        studio.review_policy = freshness.Policy(
            expires_after_seconds=6000, evidence_max_age_seconds=60
        )
        demo_identities.seed_demo(studio, "lab")
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        release_id, _ = _release(studio, login)
        requester, reviewer, owner = login("requester"), login("reviewer"), login("release-owner")
        created = requester.post(
            f"{ROOT}/requests",
            json={"workflow_id": WORKFLOW, "request_id": DOCUMENT_CASE.acr_id, "key": "refresh-lc"},
        )
        reference = created.json()["reference"]
        run_id = requester.get(f"{ROOT}/requests/{reference}").json()["run_id"]
        path = f"{ROOT}/runs/{run_id}"
        first = reviewer.get(f"{path}/packet").json()
        assert first["freshness"]["state"] == "current"
        # The source now answers later and with a changed price, after the evidence aged.
        state["clock"] += timedelta(seconds=61)
        state["source"] = state["clock"]
        state["price"] = "0.01"
        yield {
            "studio": studio,
            "state": state,
            "release_id": release_id,
            "requester": requester,
            "reviewer": reviewer,
            "owner": owner,
            "path": path,
            "run_id": run_id,
            "first": first,
        }


def _open(w, reader="reviewer"):
    """Open the stale packet; the test client runs the scheduled reread before returning."""
    calls = w["state"]["calls"]
    opened = w[reader].get(f"{w['path']}/packet")
    assert opened.status_code == 200
    return w["state"]["calls"] - calls


def _run(w):
    return w["studio"].get(admission.RUNS, w["run_id"], "lab")


def _untouched(w, status="in_review"):
    run = _run(w)
    assert run["status"] == status
    if status == "closed":
        # BU-10: retiring a suspended version closes the reviews waiting on it, at once.
        assert run["closed"]["reason"] == "release_retired"
    assert run["packet"]["digest"] == w["first"]["digest"]
    assert run["source_evidence"]["as_of"] == w["first"]["freshness"]["as_of"]
    assert not run.get("refreshed_packet")


def _repinned(w):
    run = _run(w)
    assert run["packet"]["digest"] != w["first"]["digest"]
    assert run["source_evidence"]["as_of"] == w["state"]["clock"].isoformat()


def test_a_suspended_version_is_not_read_for_until_it_is_active_again(world):
    w = world
    assert w["owner"].post(f"/api/releases/{w['release_id']}/quarantine").status_code == 200
    assert _open(w) == 0
    _untouched(w)
    stale = w["reviewer"].get(f"{w['path']}/packet").json()
    # The packet says what the server knows: too old, not being read, and why no one can decide.
    assert stale["freshness"]["state"] == "stale"
    assert stale["version_refusal"]["code"] == "release_inactive"
    assert "is suspended" in stale["version_refusal"]["message"]
    refused = w["reviewer"].post(f"{w['path']}/decision", json={"action": "approve"})
    # Its age is checked first, so that refusal names it; either way nothing is decided.
    assert (refused.status_code, refused.json()["code"]) == (409, "review_evidence_stale")

    assert w["owner"].post(f"/api/releases/{w['release_id']}/restore").status_code == 200
    # Activation reruns the frozen cases on the same synthetic source, so they see its usual
    # price; the changed price returns for the reread.
    w["state"]["price"] = None
    activated = w["owner"].post(f"/api/releases/{w['release_id']}/activate")
    assert activated.status_code == 200, activated.text
    w["state"]["price"] = "0.01"
    assert _open(w) > 0  # active again: the stale packet is read again
    _repinned(w)
    current = w["reviewer"].get(f"{w['path']}/packet").json()
    assert current["freshness"]["state"] == "current" and current["version_refusal"] is None
    decided = w["reviewer"].post(
        f"{w['path']}/decision", json={"action": "approve", "packet_digest": current["digest"]}
    )
    assert decided.status_code == 200 and decided.json()["status"] == "approved"


def test_a_suspension_during_the_read_stops_the_commit(world):
    w = world
    w["state"]["during"] = lambda: w["studio"].quarantine(
        "lab", w["release_id"], actor="release-owner"
    )
    assert _open(w) > 0
    _untouched(w)


def test_a_version_retired_while_suspended_is_not_read_for(world):
    w = world
    assert w["owner"].post(f"/api/releases/{w['release_id']}/quarantine").status_code == 200
    assert w["owner"].post(f"/api/releases/{w['release_id']}/retire").status_code == 200
    assert _open(w) == 0
    _untouched(w, status="closed")
    closed = w["reviewer"].get(f"{w['path']}/packet").json()
    assert closed["run"]["status"] == closed["freshness"]["state"] == "closed"
    assert closed["version_refusal"] is None


def test_a_version_retired_while_active_is_read_for_in_its_window(world):
    w = world
    assert w["owner"].post(f"/api/releases/{w['release_id']}/retire").status_code == 200
    stale = w["reviewer"].get(f"{w['path']}/packet").json()
    assert stale["freshness"]["state"] == "reading_again" and stale["version_refusal"] is None
    _repinned(w)


def test_a_current_packet_on_a_suspended_version_names_why_no_one_can_decide(world):
    w = world
    w["state"]["price"] = None
    assert _open(w) > 0  # read while active: current again
    assert w["owner"].post(f"/api/releases/{w['release_id']}/quarantine").status_code == 200
    packet = w["reviewer"].get(f"{w['path']}/packet").json()
    assert packet["freshness"]["state"] == "current"
    assert packet["version_refusal"]["code"] == "release_inactive"
    refused = w["reviewer"].post(
        f"{w['path']}/decision", json={"action": "approve", "packet_digest": packet["digest"]}
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "release_inactive")
    assert refused.json()["message"] == packet["version_refusal"]["message"]


def test_an_active_version_reports_no_refusal(world):
    w = world
    packet = w["reviewer"].get(f"{w['path']}/packet").json()
    assert packet["freshness"]["state"] == "reading_again" and packet["version_refusal"] is None


def test_the_submitter_s_rights_do_not_gate_a_reviewer_s_reread(world):
    w = world
    w["studio"].revoke("lab", "requester", "submit", actor="grant_admin")
    assert _open(w) > 0
    _repinned(w)


def test_the_submitter_reading_their_own_packet_still_asks_for_the_reread(world):
    w = world
    assert _open(w, reader="requester") > 0
    _repinned(w)
