"""One metadata-only record for each attachment handed to a reader (`06-SPECS.md` 4.7, 14).

The Studio hands a fetched file to the reader only after it has checked the caller and the
pin again and found that the decoded bytes it holds have the digest pinned for that file.
It then writes exactly one access record: who, which run, that it was an attachment, when,
which attachment and that verified digest. No bytes and no text are kept. A refusal, a
revocation between the fetch and the record, or bytes that do not match write nothing. The
source here is synthetic and in process; nothing leaves the machine.
"""

import hashlib
from contextlib import ExitStack
from dataclasses import replace

import pytest
from workflow_studio_server import attachment_reviews, content_access, demo_identities, scope_grants
from workflow_studio_server.api import create_app
from workflow_studio_server.pricing_v2 import admission, pack
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

CORPUS = build_corpus()
ROOT = "/api/pricing-review/v2"
WITH_DOCUMENT = CORPUS.cases[27].request  # case 28: one document, in SYN-MERCURY


@pytest.fixture
def handed(tmp_path, monkeypatch):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "v2-downloads.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        active_release(monkeypatch, pin_of(installed_table()))
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        clients = {s: login(s) for s in ("requester", "reviewer", "analyst", "auditor")}
        sent = clients["requester"].post(
            f"{ROOT}/requests",
            json={"workflow_id": WORKFLOW, "request_id": WITH_DOCUMENT.acr_id, "key": "dl-1"},
        )
        assert sent.status_code == 202, sent.text
        run_id = (
            clients["requester"].get(f"{ROOT}/requests/{sent.json()['reference']}").json()["run_id"]
        )
        files = clients["reviewer"].get(f"{ROOT}/runs/{run_id}/attachments").json()
        url = f"{ROOT}/runs/{run_id}/attachments/{files[0]['attachment_id']}"
        yield studio, clients, run_id, files[0], url, monkeypatch


def _attachment_reads(studio, run_id):
    return [
        r for r in content_access.reads_of(studio, "lab", run_id) if r["content"] == "attachment"
    ]


def test_an_entitled_download_writes_one_record_with_the_verified_digest(handed):
    studio, clients, run_id, pinned, url, _ = handed
    got = clients["reviewer"].get(url)
    assert got.status_code == 200
    handed_digest = hashlib.sha256(got.content).hexdigest()
    assert handed_digest == pinned["bytes_digest"]
    [record] = _attachment_reads(studio, run_id)
    assert record == {
        "reader": "reviewer",
        "request_id": run_id,
        "content": "attachment",
        "read_at": record["read_at"],
        "attachment_id": pinned["attachment_id"],
        "bytes_digest": handed_digest,
    }
    # Metadata only: nothing of the file is in the record.
    assert got.content.decode("utf-8", "replace")[:40] not in repr(record)
    # Each download is one read; a second one is a second record.
    assert clients["reviewer"].get(url).status_code == 200
    assert len(_attachment_reads(studio, run_id)) == 2


def test_bytes_that_do_not_match_the_pin_are_withheld_and_not_recorded(handed):
    studio, clients, run_id, _, url, monkeypatch = handed
    real = attachment_reviews.fetch_pinned

    def altered(broker, request_id, edition, info):
        # As a remote answer could arrive: well formed, but not the file that was pinned.
        file = real(broker, request_id, edition, info)
        return replace(file, data=file.data + b" ")

    monkeypatch.setattr(attachment_reviews, "fetch_pinned", altered)
    refused = clients["reviewer"].get(url)
    assert refused.status_code == 502
    assert refused.json()["code"] == "attachment_not_available"
    assert _attachment_reads(studio, run_id) == []


def test_a_scope_revoked_between_the_fetch_and_the_record_writes_nothing(handed):
    studio, clients, run_id, _, url, monkeypatch = handed
    real = attachment_reviews.fetch_pinned

    def revoked_in_flight(broker, request_id, edition, info):
        file = real(broker, request_id, edition, info)
        scope_grants.change(studio, "lab", "release-owner", pack.TYPE_ID, "reviewer", [])
        return file

    monkeypatch.setattr(attachment_reviews, "fetch_pinned", revoked_in_flight)
    refused = clients["reviewer"].get(url)
    assert refused.status_code == 403
    assert _attachment_reads(studio, run_id) == []


def test_a_reader_without_entitlement_is_refused_before_any_fetch(handed):
    studio, clients, run_id, _, url, monkeypatch = handed
    fetched = []
    real = attachment_reviews.fetch_pinned
    monkeypatch.setattr(
        attachment_reviews,
        "fetch_pinned",
        lambda *a, **k: fetched.append(a[1]) or real(*a, **k),
    )
    refused = clients["analyst"].get(url)
    assert refused.status_code == 403 and refused.json()["code"] == "content_not_permitted"
    assert fetched == [] and _attachment_reads(studio, run_id) == []


def test_the_auditor_sees_which_file_was_handed_and_its_digest(handed):
    studio, clients, run_id, pinned, url, _ = handed
    assert clients["reviewer"].get(url).status_code == 200
    scope_grants.change(studio, "lab", "release-owner", pack.TYPE_ID, "auditor", ["SYN-MERCURY"])
    listed = clients["auditor"].get(f"/api/runs/{run_id}/access-records")
    assert listed.status_code == 200, listed.text
    [row] = [r for r in listed.json() if r["content"] == "attachment"]
    assert (row["attachment_id"], row["bytes_digest"]) == (
        pinned["attachment_id"],
        pinned["bytes_digest"],
    )
    assert admission.RUNS != "run"
