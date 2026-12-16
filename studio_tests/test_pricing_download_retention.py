"""A pricing v2 run's attachment download records under request retention (06-SPECS 14, DA-04).

A download through the broker leaves an intent and a receipt keyed by its call ID and bound
to its run. When the run is retained they go with it, finished or interrupted, while the
access record of a successful download stays for its own period, and the request's key and
index stay as before. A download that meets a sweep is refused: nothing of a retained run is
written again and nothing is handed over. The broker here is the synthetic in-process
stand-in from the integration test; nothing leaves the machine.
"""

from datetime import UTC, datetime, timedelta

import pytest
from workflow_studio_server import content_access
from workflow_studio_server.contracts import Denied
from workflow_studio_server.pricing_v2 import admission

from studio_tests.test_pricing_download_integration import (
    ROOT,
    Dispatch,
    fetch,
    kept,
    reads,
)
from studio_tests.test_pricing_download_integration import run as run  # noqa: F401 (fixture)

KINDS = (admission.DOWNLOAD_INTENTS, admission.DOWNLOAD_RECEIPTS)
POLICY = content_access.RetentionPolicy(requests=timedelta(days=30))


class Interrupted(BaseException):
    """A process stopped mid-download: the intent is saved and nothing after it."""


def _later(days: int) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def _return(studio, run_id):
    reviewer = studio.local_reviewer
    packet = reviewer.get(f"{ROOT}/runs/{run_id}/packet").json()
    decided = reviewer.post(
        f"{ROOT}/runs/{run_id}/decision",
        json={
            "action": "return",
            "reason": "The synthetic price needs correcting.",
            "not_raiser_confirmed": True,
            "packet_digest": packet["digest"],
        },
    )
    assert decided.status_code == 200, decided.text


def _of(studio, run_id):
    return [
        (kind, record["binding"]["call_id"])
        for kind in KINDS
        for record in kept(studio, kind)
        if record["binding"]["run_id"] == run_id
    ]


def _retain(studio, days=31):
    report = content_access.run_retention(studio, "lab", POLICY, now=_later(days))
    assert report is not None
    return report


def test_a_retained_run_takes_finished_and_interrupted_download_records_with_it(run):
    studio, run_id, pinned = run
    fetch(studio, run_id, pinned, Dispatch(studio))
    interrupted = Dispatch(studio)

    def stop():
        raise Interrupted

    interrupted.on_fetch = stop
    with pytest.raises(Interrupted):
        fetch(studio, run_id, pinned, interrupted)
    assert len(kept(studio, admission.DOWNLOAD_INTENTS)) == 2
    assert len(kept(studio, admission.DOWNLOAD_RECEIPTS)) == 1
    # Another run's record, by its binding, is not chosen.
    other = {**kept(studio, admission.DOWNLOAD_INTENTS)[0]}
    other["binding"] = {**other["binding"], "run_id": "run-not-retained", "call_id": "dl_other"}
    studio.put(admission.DOWNLOAD_INTENTS, "dl_other", "lab", other)
    indexes = {k: list(studio.keys(k, "lab", 10_000)) for k in admission.KEPT}
    _return(studio, run_id)

    report = _retain(studio)
    assert run_id in report.deleted["requests"]
    assert _of(studio, run_id) == []
    assert [r["binding"]["call_id"] for r in kept(studio, admission.DOWNLOAD_INTENTS)] == [
        "dl_other"
    ]
    assert content_access.retention_proven(studio, "lab", run_id)
    assert studio.audit_chain.verify("lab")["status"] == "ok"
    # The successful download's access record stays for its own period; keys and indexes stay.
    assert len(reads(studio, run_id)) == 1
    assert {k: list(studio.keys(k, "lab", 10_000)) for k in admission.KEPT} == indexes
    swept = content_access.run_retention(
        studio,
        "lab",
        content_access.RetentionPolicy(access_records=timedelta(days=1)),
        now=_later(32),
    )
    assert swept is not None and swept.counts["access_records"] >= 1
    assert reads(studio, run_id) == []


def test_a_sweep_during_the_fetch_leaves_no_receipt_and_no_access_record(run):
    studio, run_id, pinned = run
    _return(studio, run_id)
    broker = Dispatch(studio)
    broker.on_fetch = lambda: _retain(studio)
    with pytest.raises(Denied) as refused:
        fetch(studio, run_id, pinned, broker)
    assert refused.value.status == 404 and len(broker.calls) == 1
    assert _of(studio, run_id) == [] and reads(studio, run_id) == []
    assert content_access.retention_proven(studio, "lab", run_id)
    assert studio.audit_chain.verify("lab")["status"] == "ok"


def test_a_sweep_before_the_intent_asks_the_broker_nothing(run, monkeypatch):
    studio, run_id, pinned = run
    _return(studio, run_id)
    saving = admission._StoreLedger.save_intent

    def swept_first(self, intent):
        _retain(studio)
        return saving(self, intent)

    monkeypatch.setattr(admission._StoreLedger, "save_intent", swept_first)
    broker = Dispatch(studio)
    with pytest.raises(Denied) as refused:
        fetch(studio, run_id, pinned, broker)
    assert refused.value.status == 404 and broker.calls == []
    assert _of(studio, run_id) == [] and reads(studio, run_id) == []
