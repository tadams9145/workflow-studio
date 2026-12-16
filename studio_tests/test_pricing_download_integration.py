"""A reader's attachment download through the broker, composed end to end in process.

Studio's path (``admission.download_through_broker``) with lane 9H's single access record,
the shared download contract (intent, bounded attempts, receipt), the canonical
``fetch-attachment`` reference, and lane 9I's encoder and decoder. The broker side here is a
stand-in for lane 7D's dispatch over lane 9I's ``AttachmentBroker`` and the synthetic source:
no socket, no service, no live source. Lane 7D's loopback test proves the real transport.
"""

import hashlib
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from workflow_studio_server import content_access, demo_identities, scope_grants
from workflow_studio_server.api import create_app
from workflow_studio_server.broker import attachment_operations as ops
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.interfaces import broker as contract
from workflow_studio_server.pricing_v2 import admission, pack, real
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release, installed_table, pin_of
from studio_tests.pricing_worker_client import PricingClient
from studio_tests.security_fixtures import enroll_test_principal

CORPUS = build_corpus()
ROOT = "/api/pricing-review/v2"
WITH_DOCUMENT = CORPUS.cases[27].request  # case 28: one document, in SYN-MERCURY


class Dispatch:
    """Stands in for lane 7D's dispatch: refuse any other reference, then fetch and encode."""

    def __init__(self, studio: Studio, *, alter: bytes = b"", raises: int = 0) -> None:
        self.attachments = real.attachment_broker(real.mock_source(clock=lambda: studio.clock()))
        self.alter, self.raises = alter, raises
        self.calls: list[contract.BrokerCall] = []
        self.on_fetch: Any = None

    def invoke(self, call: contract.BrokerCall) -> contract.BrokerAnswer:
        self.calls.append(call)
        assert ops.canonical(call.operation) == "fetch"
        if self.raises:
            self.raises -= 1
            raise ConnectionError("synthetic lost connection")
        inputs = call.inputs
        manifest, _ = self.attachments.manifest(inputs["request_id"], edition=inputs["edition"])
        info = next(i for i in manifest if i.attachment_id == inputs["attachment_id"])
        file = self.attachments.fetch(
            inputs["request_id"],
            info,
            edition=inputs["edition"],
            expected_digest=inputs["expected_digest"],
        )
        if self.on_fetch is not None:
            self.on_fetch()
        if self.alter:  # well formed, but not the file that was pinned
            file = replace(file, data=file.data[: -len(self.alter)] + self.alter)
        now = datetime.now(UTC).isoformat()
        seen = file.observation
        output = file.to_wire()
        return contract.BrokerAnswer(
            "ok",
            contract.Observation(
                # The digest of the answer's output, as lane 7D's dispatch names it.
                digest(output),
                now,
                now,
                contract.SourceAnswered(
                    seen.source, seen.version, "synthetic" if seen.synthetic else "live"
                ),
            ),
            output,
        )


@pytest.fixture
def run(tmp_path, monkeypatch):
    with ExitStack() as stack:
        studio = Studio(tmp_path / "v2-broker-downloads.sqlite")
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        active_release(monkeypatch, pin_of(installed_table()))
        app = create_app(studio)

        def login(subject):
            client = stack.enter_context(PricingClient(app, studio))
            enroll_test_principal(client, subject)
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            return client

        requester, reviewer = login("requester"), login("reviewer")
        sent = requester.post(
            f"{ROOT}/requests",
            json={"workflow_id": WORKFLOW, "request_id": WITH_DOCUMENT.acr_id, "key": "bk-1"},
        )
        assert sent.status_code == 202, sent.text
        run_id = requester.get(f"{ROOT}/requests/{sent.json()['reference']}").json()["run_id"]
        pinned = reviewer.get(f"{ROOT}/runs/{run_id}/attachments").json()[0]
        studio.local_reviewer = reviewer  # the in-process route, for comparison
        yield studio, run_id, pinned


def reads(studio, run_id):
    return [
        r for r in content_access.reads_of(studio, "lab", run_id) if r["content"] == "attachment"
    ]


def kept(studio, kind):
    return [studio.get(kind, key, "lab") for key in studio.keys(kind, "lab", -1)]


def fetch(studio, run_id, pinned, broker, subject="reviewer"):
    return admission.download_through_broker(
        studio, "lab", subject, run_id, pinned["attachment_id"], broker, profile="development"
    )


def test_a_verified_download_has_its_intent_receipt_and_one_access_record(run):
    studio, run_id, pinned = run
    broker = Dispatch(studio)
    file = fetch(studio, run_id, pinned, broker)
    assert hashlib.sha256(file.data).hexdigest() == pinned["bytes_digest"]
    [record] = reads(studio, run_id)
    assert (record["attachment_id"], record["bytes_digest"]) == (
        pinned["attachment_id"],
        pinned["bytes_digest"],
    )
    [intent] = kept(studio, admission.DOWNLOAD_INTENTS)
    [receipt] = kept(studio, admission.DOWNLOAD_RECEIPTS)
    assert intent["operation"] == {
        "id": "fetch-attachment",
        "digest": ops.FETCH_REF.digest,
        "effect": "read",
    }
    assert intent["binding"]["step_id"] == "@download" and intent["binding"]["attempt"] == 1
    assert (
        receipt["status"] == "ok" and receipt["binding"]["call_id"] == intent["binding"]["call_id"]
    )
    # Metadata only: neither the bytes nor their encoding is in any record.
    import base64

    held = repr((intent, receipt, record))
    assert base64.b64encode(file.data).decode()[:24] not in held
    assert file.data[:24].decode("utf-8", "replace") not in held
    assert len(broker.calls) == 1


def test_an_answer_that_fails_studios_decoding_is_withheld_with_a_receipt_and_no_record(run):
    studio, run_id, pinned = run
    with pytest.raises(Denied) as refused:
        fetch(studio, run_id, pinned, Dispatch(studio, alter=b"!"))
    assert (refused.value.code, refused.value.status) == ("attachment_not_available", 502)
    [receipt] = kept(studio, admission.DOWNLOAD_RECEIPTS)
    assert receipt["status"] == "ok"  # what the broker said, as it said it
    assert reads(studio, run_id) == []


def test_a_scope_revoked_after_the_fetch_records_nothing(run):
    studio, run_id, pinned = run
    broker = Dispatch(studio)
    broker.on_fetch = lambda: scope_grants.change(
        studio, "lab", "release-owner", pack.TYPE_ID, "reviewer", []
    )
    with pytest.raises(Denied) as refused:
        fetch(studio, run_id, pinned, broker)
    assert refused.value.status == 403
    assert len(kept(studio, admission.DOWNLOAD_RECEIPTS)) == 1
    assert reads(studio, run_id) == []


def test_a_reader_without_entitlement_is_refused_before_anything_is_written_or_asked(run):
    studio, run_id, pinned = run
    broker = Dispatch(studio)
    with pytest.raises(Denied) as refused:
        fetch(studio, run_id, pinned, broker, subject="analyst")
    assert refused.value.code == "content_not_permitted"
    assert broker.calls == []
    assert kept(studio, admission.DOWNLOAD_INTENTS) == []
    assert kept(studio, admission.DOWNLOAD_RECEIPTS) == [] and reads(studio, run_id) == []


def test_a_broker_that_raises_is_tried_again_then_recorded_without_a_broker_observation(run):
    studio, run_id, pinned = run
    broker = Dispatch(studio, raises=3)
    with pytest.raises(Denied) as refused:
        fetch(studio, run_id, pinned, broker)
    assert refused.value.status == 502 and len(broker.calls) == 3
    [receipt] = kept(studio, admission.DOWNLOAD_RECEIPTS)
    assert receipt["status"] == "unavailable" and receipt["binding"]["attempt"] == 3
    assert receipt["observation"]["answered_by"] is None
    assert reads(studio, run_id) == []

    recovered = Dispatch(studio, raises=1)
    fetch(studio, run_id, pinned, recovered)
    assert len(recovered.calls) == 2 and len(reads(studio, run_id)) == 1


def test_the_in_process_path_and_the_broker_path_each_write_exactly_one_record(run):
    studio, run_id, pinned = run
    url = f"{ROOT}/runs/{run_id}/attachments/{pinned['attachment_id']}"
    assert studio.local_reviewer.get(url).status_code == 200  # the in-process path
    assert len(reads(studio, run_id)) == 1
    assert kept(studio, admission.DOWNLOAD_INTENTS) == []  # it makes no broker call
    fetch(studio, run_id, pinned, Dispatch(studio))  # the broker path
    assert len(reads(studio, run_id)) == 2
    assert len(kept(studio, admission.DOWNLOAD_INTENTS)) == 1
