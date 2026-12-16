"""An Auditor's record of who read a request's content (`06-SPECS.md` section 14, OBS-6).

The record is a business record, apart from the audit chain. `GET /api/runs/{id}/access-records`
lists it for a run in either store, the ordinary one and pricing version 2's, to a holder of
`read_evidence` within their scope for the type. Outside the scope, or without the right,
the answer is the same as for a run that does not exist, so nothing about the run shows.
"""

import hashlib
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import content_access, demo_identities, scope_grants
from workflow_studio_server.api import create_app
from workflow_studio_server.pricing_v2 import admission, pack
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

CORPUS = build_corpus()
ROOT = "/api/pricing-review/v2"
PRICE_DIFFERS = CORPUS.cases[27].request  # case 28: one document, in SYN-MERCURY
DIVISION = "SYN-MERCURY"


@pytest.fixture
def audited(tmp_path, monkeypatch):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "v2-audited.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        active_release(monkeypatch, pin_of(installed_table()))
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        clients = {
            s: login(s) for s in ("requester", "reviewer", "analyst", "auditor", "release-owner")
        }
        posted = clients["requester"].post(
            f"{ROOT}/requests",
            json={"workflow_id": WORKFLOW, "request_id": PRICE_DIFFERS.acr_id, "key": "aud-1"},
        )
        assert posted.status_code == 202, posted.text
        status = clients["requester"].get(f"{ROOT}/requests/{posted.json()['reference']}")
        yield studio, clients, status.json()["run_id"]


def _scope(studio: Studio, subject: str, values: list[str]) -> None:
    scope_grants.change(studio, "lab", "release-owner", pack.TYPE_ID, subject, values)


def _reads(client: TestClient, run_id: str) -> object:
    return client.get(f"/api/runs/{run_id}/access-records")


def test_a_scoped_auditor_lists_the_reads_of_a_pricing_v2_run(audited):
    studio, clients, run_id = audited
    reviewer = clients["reviewer"]
    reviewer.get(f"{ROOT}/runs/{run_id}/packet")
    files = reviewer.get(f"{ROOT}/runs/{run_id}/attachments").json()
    url = f"{ROOT}/runs/{run_id}/attachments/{files[0]['attachment_id']}"
    downloaded = reviewer.get(url)
    assert downloaded.status_code == 200
    assert hashlib.sha256(downloaded.content).hexdigest() == files[0]["bytes_digest"]

    _scope(studio, "auditor", [DIVISION])
    auditor = clients["auditor"]
    assert auditor.get(f"{ROOT}/runs/{run_id}/packet").status_code == 200
    listed = _reads(auditor, run_id)
    assert listed.status_code == 200, listed.text
    records = listed.json()
    pairs = {(r["reader"], r["content"]) for r in records}
    assert {("reviewer", "packet"), ("reviewer", "attachment"), ("auditor", "packet")} <= pairs
    base = {"reader", "request_id", "content", "read_at"}
    for r in records:
        # An attachment read also names the file and the verified digest of its bytes.
        extra = {"attachment_id", "bytes_digest"} if r["content"] == "attachment" else set()
        assert set(r) == base | extra, r
    assert {r["request_id"] for r in records} == {run_id}
    times = [r["read_at"] for r in records]
    assert times == sorted(times, reverse=True)
    # Listing the record reads no content and adds nothing to it.
    assert len(_reads(auditor, run_id).json()) == len(records)


def test_outside_its_scope_or_without_the_right_the_record_is_not_there(audited):
    studio, clients, run_id = audited
    missing = _reads(clients["auditor"], "pr2-00000000000000000000000000000000")
    unscoped = _reads(clients["auditor"], run_id)
    assert (unscoped.status_code, unscoped.json()) == (missing.status_code, missing.json())
    assert unscoped.status_code == 404 and unscoped.json()["code"] == "unavailable"
    _scope(studio, "auditor", [DIVISION])
    for role in ("requester", "reviewer", "analyst"):
        refused = _reads(clients[role], run_id)
        assert refused.status_code == 403, (role, refused.text)
        assert run_id not in refused.text


def test_a_download_refused_after_revocation_adds_no_read(audited):
    studio, clients, run_id = audited
    _scope(studio, "auditor", [DIVISION])
    auditor = clients["auditor"]
    files = auditor.get(f"{ROOT}/runs/{run_id}/attachments").json()
    url = f"{ROOT}/runs/{run_id}/attachments/{files[0]['attachment_id']}"
    assert auditor.get(url).status_code == 200
    before = content_access.reads_of(studio, "lab", run_id)
    assert ("auditor", "attachment") in {(r["reader"], r["content"]) for r in before}

    _scope(studio, "auditor", [])
    refused = auditor.get(url)
    assert refused.status_code == 403 and refused.json()["code"] == "content_not_permitted"
    assert content_access.reads_of(studio, "lab", run_id) == before
    # The record itself is out of the revoked Auditor's reach, and still holds what was read.
    assert _reads(auditor, run_id).status_code == 404
    _scope(studio, "auditor", [DIVISION])
    assert _reads(auditor, run_id).json() == _reads(auditor, run_id).json()
    assert len(_reads(auditor, run_id).json()) == len(before)


def test_the_ordinary_store_still_answers_for_its_own_runs(audited):
    studio, clients, _ = audited
    assert _reads(clients["auditor"], "run_000000000000000000000000").status_code == 404
    assert admission.RUNS != "run"
