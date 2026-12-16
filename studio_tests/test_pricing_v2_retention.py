"""Pricing v2 result disclosure and retention (`06-SPECS.md` section 14, OBS-6, DA-04).

A decision that returns the saved result is a read of that result and is recorded once. A
decided or expired v2 run goes with its saved result and attachment pin when its period has
passed, through lane 7E's writer with signed proof, so the audit chain still verifies. The
admission, the sent key and the record's index stay: a key stays consumed and a record never
gets a second run. Lane 9I's records of attachment downloads are swept with the other reads.
"""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta

import pytest
from workflow_studio_server import content_access, demo_identities, finance
from workflow_studio_server.api import create_app
from workflow_studio_server.pricing_v2 import admission
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

CORPUS = build_corpus()
ROOT = "/api/pricing-review/v2"
STANDARD = CORPUS.cases[11].request  # case 12: standard review, one document
RETURNED = CORPUS.cases[27].request  # case 28: returned to the preparer
POLICY = content_access.RetentionPolicy(requests=timedelta(days=30))


@pytest.fixture
def v2(tmp_path, monkeypatch):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "v2-retention.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        active_release(monkeypatch, pin_of(installed_table()))
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        clients = {s: login(s) for s in ("requester", "reviewer", "analyst")}
        yield studio, clients


def _send(clients, request_id, key):
    sent = clients["requester"].post(
        f"{ROOT}/requests", json={"workflow_id": WORKFLOW, "request_id": request_id, "key": key}
    )
    assert sent.status_code == 202, sent.text
    reference = sent.json()["reference"]
    return reference, clients["requester"].get(f"{ROOT}/requests/{reference}").json()["run_id"]


def _decide(clients, run_id, action):
    packet = clients["reviewer"].get(f"{ROOT}/runs/{run_id}/packet").json()
    body = {"action": action, "not_raiser_confirmed": True, "packet_digest": packet["digest"]}
    if action == "return":
        body["reason"] = "The synthetic price needs correcting."
    return clients["reviewer"].post(f"{ROOT}/runs/{run_id}/decision", json=body)


def _later(days: int) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def _result_reads(studio, run_id):
    return [
        (r["reader"], r["content"])
        for r in content_access.reads_of(studio, "lab", run_id)
        if r["content"] == "result"
    ]


def test_a_decision_that_returns_the_result_records_that_read_once(v2):
    studio, clients = v2
    _, approved = _send(clients, STANDARD.acr_id, "disclose-1")
    decided = _decide(clients, approved, "approve")
    assert decided.status_code == 200, decided.text
    assert decided.json()["result"] is not None
    assert _result_reads(studio, approved) == [("reviewer", "result")]
    # A retry of the decision is refused and records nothing more.
    assert _decide(clients, approved, "approve").status_code == 409
    assert _result_reads(studio, approved) == [("reviewer", "result")]

    _, returned = _send(clients, RETURNED.acr_id, "disclose-2")
    answered = _decide(clients, returned, "return")
    assert answered.status_code == 200 and answered.json()["result"] is None
    assert _result_reads(studio, returned) == []
    # The submitter's own result read is recorded by its own route, as before.
    release = studio.get(admission.RUNS, approved, "lab")["release"]["release_id"]
    got = clients["requester"].get(f"{ROOT}/runs/{approved}/result", params={"release_id": release})
    assert got.status_code == 200
    assert ("requester", "result") in _result_reads(studio, approved)


def test_decided_v2_runs_go_with_their_result_and_pin_and_the_chain_still_verifies(v2):
    studio, clients = v2
    reference, approved = _send(clients, STANDARD.acr_id, "keep-1")
    _decide(clients, approved, "approve")
    _, returned = _send(clients, RETURNED.acr_id, "keep-2")
    _decide(clients, returned, "return")
    assert studio.get(admission.RESULTS, approved, "lab")
    kept = {k: list(studio.keys(k, "lab", 10_000)) for k in admission.KEPT}
    assert studio.audit_chain.verify("lab")["status"] == "ok"

    early = content_access.run_retention(studio, "lab", POLICY, now=_later(10))
    assert early is not None and early.counts["requests"] == 0
    report = content_access.run_retention(studio, "lab", POLICY, now=_later(31))
    assert report is not None
    assert set(report.deleted["requests"]) == {approved, returned}
    for run_id in (approved, returned):
        for kind in (admission.RUNS, admission.RESULTS, admission.PINS):
            assert studio.get(kind, run_id, "lab", required=False) is None, (kind, run_id)
        assert content_access.retention_proven(studio, "lab", run_id)
    # Keys and indexes stay, so a key stays consumed and a record gets no second run.
    assert {k: list(studio.keys(k, "lab", 10_000)) for k in admission.KEPT} == kept
    assert studio.audit_chain.verify("lab")["status"] == "ok"
    assert studio.audit_chain.verify("lab")["status"] == "ok"
    entry = [e for e in studio.audit_chain.entries("lab", 0) if e["action"] == "retention"][-1]
    assert entry["target"] == "requests=2;access_records=0;deleted_drafts=0"

    # Nothing of the run is readable now, to anyone; its requester sees that it was retained.
    for role in ("requester", "reviewer", "analyst"):
        for path in (f"{ROOT}/runs/{approved}", f"{ROOT}/runs/{approved}/packet"):
            gone = clients[role].get(path)
            assert (gone.status_code, gone.json()["code"]) == (404, "unavailable"), (role, path)
    rows = {r["reference"]: r for r in clients["requester"].get(f"{ROOT}/requests").json()}
    assert rows[reference]["run_status"] == "retained"
    # Sending the same record again admits nothing new.
    resent = clients["requester"].post(
        f"{ROOT}/requests",
        json={"workflow_id": WORKFLOW, "request_id": STANDARD.acr_id, "key": "keep-1-again"},
    )
    assert resent.status_code == 202, resent.text
    again_ref = resent.json()["reference"]
    admission.process_pending(studio, "lab", admission.real_admitter(studio))
    again = clients["requester"].get(f"{ROOT}/requests/{again_ref}").json()
    assert again["state"] == "refused" and "run_id" not in again
    assert approved not in studio.keys(admission.RUNS, "lab", 10_000)

    # A second sweep finds nothing more and the chain stays whole.
    second = content_access.run_retention(studio, "lab", POLICY, now=_later(32))
    assert second is not None and second.counts["requests"] == 0
    assert studio.audit_chain.verify("lab")["status"] == "ok"


def test_unfinished_v2_runs_stay_and_no_period_touches_nothing(v2):
    studio, clients = v2
    _, waiting = _send(clients, STANDARD.acr_id, "wait-1")
    assert content_access.run_retention(studio, "lab", content_access.RetentionPolicy()) is None
    # Still inside its review window: not finished, so never chosen, whatever the period.
    report = content_access.run_retention(studio, "lab", POLICY, now=_later(0))
    assert report is not None and waiting not in report.deleted["requests"]
    assert studio.get(admission.RUNS, waiting, "lab")["status"] == "in_review"


def test_an_expired_v2_review_goes_once_its_window_and_period_have_passed(v2):
    studio, clients = v2
    _, waiting = _send(clients, STANDARD.acr_id, "expire-1")
    run = studio.get(admission.RUNS, waiting, "lab")
    window, _ = admission._limits(studio, run)
    ended = datetime.fromisoformat(run["created_at"]) + timedelta(seconds=window)
    before_end = (ended + POLICY.requests - timedelta(minutes=1)).isoformat()
    after_end = (ended + POLICY.requests + timedelta(minutes=1)).isoformat()
    studio.clock = lambda: after_end  # type: ignore[method-assign]
    kept = content_access.run_retention(studio, "lab", POLICY, now=before_end)
    assert kept is not None and waiting not in kept.deleted["requests"]
    gone = content_access.run_retention(studio, "lab", POLICY, now=after_end)
    assert gone is not None and waiting in gone.deleted["requests"]
    assert studio.audit_chain.verify("lab")["status"] == "ok"


def test_attachment_download_records_are_swept_with_the_other_reads(v2):
    studio, _ = v2
    old, new = "dl-old-0001", "dl-new-0001"
    for key, at in ((old, "2020-01-01T00:00:00+00:00"), (new, _later(0))):
        with studio.joined():
            finance.write(
                studio,
                "lab",
                content_access.ATTACHMENT_ACCESS_KIND,
                key,
                {
                    "who": "reviewer",
                    "request_id": "SYN-1",
                    "run_id": "run-x",
                    "kind": "attachment",
                    "at": at,
                },
            )
    policy = content_access.RetentionPolicy(access_records=timedelta(days=30))
    report = content_access.run_retention(studio, "lab", policy, now=_later(1))
    assert report is not None and report.deleted["access_records"] == [old]
    kind = content_access.ATTACHMENT_ACCESS_KIND
    assert studio.get(kind, old, "lab", required=False) is None
    assert studio.get(kind, new, "lab")
    assert studio.audit_chain.verify("lab")["status"] == "ok"


def test_a_v2_run_lost_without_proof_is_a_fault_not_a_retention(v2):
    studio, clients = v2
    _, lost = _send(clients, STANDARD.acr_id, "lost-1")
    from workflow_studio_server.store.testing import connection

    with connection(studio):
        connection(studio).execute(
            "DELETE FROM documents WHERE kind=? AND id=? AND team='lab'", (admission.RUNS, lost)
        )
    assert not content_access.retention_proven(studio, "lab", lost)
    listed = clients["requester"].get(f"{ROOT}/requests")
    assert (listed.status_code, listed.json()["code"]) == (409, "request_integrity")
