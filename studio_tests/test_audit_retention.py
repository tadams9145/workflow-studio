"""Exercise DA-04's deletion evidence against the real Studio writer and verifier."""

from contextlib import ExitStack
from datetime import datetime, timedelta

import pytest
from workflow_studio_server import audit_retention, recording
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.runtime import Studio

from studio_tests.test_release_suspension import (
    decision,
    supplier_release,
    waiting_review,
    workspace,
)

TEAM = "lab"
PERIOD = timedelta(days=1)


@pytest.fixture
def completed(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        release, inputs = supplier_release(space)
        space["release-owner"].client.activate(release)
        run, review = waiting_review(space, release, inputs, "retention-original")
        response = space["reviewer"].post(
            f"/api/reviews/{review}/decisions", decision(space, review).model_dump()
        )
        assert response.is_success, response.text
        while space.studio.work_next():
            pass
        saved = space.studio.get("run", run, TEAM)
        assert saved["status"] == "completed"
        space.clock.now = datetime.fromisoformat(saved["finished_at"])
        yield space.studio, release, inputs, run, review


def sweep(s, *, runs=(), access=(), requests=PERIOD, access_records=None, advance=2):
    moment = datetime.fromisoformat(s.clock()) + timedelta(days=advance)
    selected = {"requests": list(runs), "access_records": list(access), "deleted_drafts": []}
    return audit_retention.apply(
        s,
        TEAM,
        selected,
        now=moment,
        requests=requests,
        access_records=access_records,
    )


def test_retention_proves_run_and_review_deletion_and_reserves_request_key(completed, tmp_path):
    s, release, inputs, run, review = completed
    before = s.audit_chain.verify(TEAM)
    raw = s.get("run", run, TEAM)
    receipts = list(raw["receipts"].values())
    key = s.request_key("requester", "retention-original")
    owner = digest(["workflow-studio.request.owner.v1", "retention-original"])
    s.put(
        "type_request",
        key,
        TEAM,
        {"inputs": inputs, "release_id": release, "form_digest": digest(inputs)},
    )
    s.put("access_record", "old-access", TEAM, {"read_at": s.clock()})
    s.put(
        "access_record",
        "new-access",
        TEAM,
        {
            "read_at": (datetime.fromisoformat(s.clock()) + PERIOD * 2).isoformat(),
        },
    )
    recording.change(
        s,
        TEAM,
        "studio",
        "certify",
        "certification",
        "test-certification",
        digest(release),
        recording.Change("certification", "test-certification", {"release": release}),
        actor_kind="system",
    )
    protected = {
        kind: s.keys(kind, TEAM, -1)
        for kind in ("release", "release_governance", "operation", "certification", "audit_access")
    }
    sweep(s, runs=[run], access=["old-access"], access_records=PERIOD)
    assert s.audit_chain.verify(TEAM, incremental=True)["status"] == "ok"
    for kind, identity in [
        ("run", run),
        ("review", review),
        ("checkpoint_head", run),
        ("type_request", key),
        ("access_record", "old-access"),
        *((kind, receipt) for receipt in receipts for kind in ("receipt", "receipt_source")),
    ]:
        assert s.get(kind, identity, TEAM, required=False) is None
    assert not s.store.checkpoint_ids(TEAM, run)
    assert s.get("access_record", "new-access", TEAM)
    assert s.get("request", key, TEAM)["run_id"] == run
    assert s.get("request_owner", owner, TEAM)["actor"] == "requester"
    assert {kind: s.keys(kind, TEAM, -1) for kind in protected} == protected
    # Called directly, without lane 9H's scheduler, the writer leaves no proof that this run
    # was retained, so its key is refused as a fault; it never makes another run.
    with pytest.raises(Denied) as consumed:
        s.submit(TEAM, release, inputs, "retention-original", actor="requester")
    assert consumed.value.code == "request_integrity"
    last = s.audit_chain.tail(TEAM)
    assert last["action"] == "retention"
    assert last["target"] == "requests=1;access_records=1;deleted_drafts=0"
    assert last["digest"] == digest(
        {
            "requests": [run],
            "access_records": ["old-access"],
            "deleted_drafts": [],
        }
    )
    assert run not in str(last) and review not in str(last)
    assert s.audit_chain.verify(TEAM, incremental=True) == {
        "status": "ok",
        "sequence": before["sequence"] + 2,
    }
    assert s.audit_chain.verify(TEAM)["status"] == "ok"
    s.close()
    reopened = Studio(tmp_path / "workspace.sqlite")
    try:
        assert reopened.audit_chain.verify(TEAM)["status"] == "ok"
    finally:
        reopened.close()


def test_retention_proof_does_not_excuse_an_unrelated_deletion(completed):
    s, _, _, run, _ = completed
    release = s.publish(TEAM, "service-brief", 1)["id"]
    s.activate(TEAM, release, actor="publisher")
    other = s.run(TEAM, release, {"case_id": "CASE-1042"}, "retention-unrelated", actor="requester")
    assert other["status"] == "completed"
    sweep(s, runs=[run])
    assert s.audit_chain.verify(TEAM)["status"] == "ok"
    with s.store.write() as tx:
        tx.delete("run", other["id"], TEAM)
    assert s.audit_chain.verify(TEAM, incremental=True)["reason"] == "audit_without_authority"


def test_retention_disables_by_default_and_records_each_configured_task(completed):
    s, _, _, run, _ = completed
    before = s.audit_chain.tail(TEAM)
    assert sweep(s, requests=None) is None
    assert s.audit_chain.tail(TEAM) == before
    assert s.get("run", run, TEAM)
    sweep(s, runs=[run])
    sweep(s)
    after = s.audit_chain.tail(TEAM)
    assert after["sequence"] == before["sequence"] + 2
    assert after["target"] == "requests=0;access_records=0;deleted_drafts=0"
    assert s.audit_chain.verify(TEAM)["status"] == "ok"


def test_retention_leaves_ineligible_and_already_damaged_authority(completed):
    s, _, _, run, review = completed
    before = s.audit_chain.tail(TEAM)
    with pytest.raises(Denied, match="retention_ineligible"):
        sweep(s, runs=[run], advance=0)
    assert s.audit_chain.tail(TEAM) == before
    packet = s.get("review", review, TEAM)["packet"]
    with s.store.write() as tx:
        tx.delete("receipt", next(iter(packet["receipt_digests"])), TEAM)
    with pytest.raises(Denied, match="retention_audit_unverified"):
        sweep(s, runs=[run])
    assert s.audit_chain.tail(TEAM) == before
    assert s.get("run", run, TEAM)
    assert s.get("review", review, TEAM)
    assert s.audit_chain.verify(TEAM)["reason"] == "review_receipt"


def test_retention_rolls_back_deletions_if_the_audit_write_fails(completed, monkeypatch):
    s, _, _, run, review = completed
    before = s.audit_chain.tail(TEAM)

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic audit write failure")

    monkeypatch.setattr(recording, "change", fail)
    with pytest.raises(RuntimeError, match="synthetic audit write failure"):
        sweep(s, runs=[run])
    assert s.get("run", run, TEAM)
    assert s.get("review", review, TEAM)
    assert s.audit_chain.tail(TEAM) == before
    assert s.audit_chain.verify(TEAM)["status"] == "ok"


def test_retention_without_proof_does_not_cover_an_independent_deletion(completed):
    s, _, _, run, review = completed
    with s.store.write() as tx:
        tx.delete("run", run, TEAM)
        tx.delete("review", review, TEAM)
        recording.change(
            s,
            TEAM,
            "studio",
            "retention",
            "retention",
            "requests=1;access_records=0;deleted_drafts=0",
            digest({"requests": [run], "access_records": [], "deleted_drafts": []}),
            actor_kind="system",
        )
    assert s.audit_chain.verify(TEAM)["reason"] == "audit_without_authority"


def test_a_retention_proof_cannot_be_reused(completed):
    s, _, _, run, _ = completed
    entry = sweep(s, runs=[run])
    assert entry is not None
    assert s.audit_chain.verify(TEAM)["status"] == "ok"
    recording.change(
        s,
        TEAM,
        "studio",
        "retention",
        "retention",
        entry["target"],
        entry["digest"],
        actor_kind="system",
        retention_proofs=entry["retention_proofs"],
    )
    assert s.audit_chain.verify(TEAM, incremental=True)["reason"] == "retention_proof"


def test_retention_cannot_retire_protected_authority(completed):
    s, release, _, _, _ = completed
    original = s.store.signed("release", release, TEAM)
    assert original is not None
    body, _, sequence = original
    proof = recording.retention_proof("release", release, sequence, digest(body))
    with s.store.write() as tx:
        tx.delete("release", release, TEAM)
        recording.change(
            s,
            TEAM,
            "studio",
            "retention",
            "retention",
            "requests=1",
            digest(release),
            actor_kind="system",
            retention_proofs=[proof],
        )
    assert s.audit_chain.verify(TEAM)["reason"] == "retention_proof"


def test_retention_before_restore_is_reported_and_can_run_again(completed, tmp_path):
    import shutil
    import sqlite3
    from contextlib import closing

    from workflow_studio_server.store.testing import connection

    s, _, _, run, review = completed
    backup = tmp_path / "before-retention.sqlite"
    with closing(sqlite3.connect(backup)) as archive:
        connection(s).backup(archive)
    entry = sweep(s, runs=[run])
    s.close()
    shutil.copyfile(backup, tmp_path / "workspace.sqlite")

    restored = Studio(tmp_path / "workspace.sqlite")
    try:
        assert restored.audit_chain.status(TEAM) == "restore_required"
        with pytest.raises(Denied, match="retention_audit_unverified"):
            sweep(restored, runs=[run])
        report = restored.audit_chain.reconcile(TEAM, "publisher")
        assert report["lost"] == [entry]
        assert restored.get("run", run, TEAM)
        assert restored.get("review", review, TEAM)
        assert restored.audit_chain.verify(TEAM)["status"] == "ok"
        sweep(restored, runs=[run])
        assert restored.get("run", run, TEAM, required=False) is None
        assert restored.audit_chain.verify(TEAM, incremental=True)["status"] == "ok"
    finally:
        restored.close()
