"""One storage contract, run against every store (06-SPECS section 2.2, "How it is proved").

A module that imports these tests provides three fixtures: ``store`` (an open, writable
store), ``tamper`` (``tamper(kind, key, team, text)`` replaces a row's stored body without
re-signing it) and ``reopen`` (closes ``store`` and returns a new store on the same data).
"""

import pytest
from workflow_studio_server.contracts import Denied

KEY = bytes(range(32))


class Ring:
    """A signer with the key ring's interface: a key name and an audit sequence."""

    def __init__(self, name: str, key: bytes):
        from workflow_studio_server.row_auth import row_mac

        self._mac = lambda *parts: row_mac(key, *parts)
        self.name = name

    def sign(self, kind, identity, team, body, namespace, sequence=0):
        return f"ring:{self.name}:{sequence}:" + self._mac(
            kind, identity, team, {"s": sequence, "b": body}, namespace
        )

    def verify(self, kind, identity, team, body, namespace, signature):
        _, name, number, _ = signature.split(":", 3)
        if (
            name != self.name
            or self.sign(kind, identity, team, body, namespace, int(number)) != signature
        ):
            raise ValueError("bad signature")
        return name, int(number)


def test_signed_documents_verify_and_refuse_tampering(store, tamper):
    with store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1, "text": "Grüße — ☃"})
    assert store.get("note", "a", "lab") == {"n": 1, "text": "Grüße — ☃"}
    assert store.get("note", "b", "lab", required=False) is None
    with pytest.raises(Denied) as missing:
        store.get("note", "b", "lab")
    assert (missing.value.code, missing.value.status) == ("unavailable", 404)
    tamper("note", "a", "lab", '{"n": 2, "text": "x"}')
    with pytest.raises(Denied) as damaged:
        store.get("note", "a", "lab")
    assert (damaged.value.code, damaged.value.status) == ("integrity_failed", 409)


def test_the_body_text_is_kept_exactly(store, reopen):
    body = {"b": 1, "a": [1.0, 1e100, "x"], "nested": {"z": None, "y": True}}
    with store.write() as tx:
        tx.put("note", "exact", "lab", body)
    again = reopen()
    assert again.get("note", "exact", "lab") == body


def test_insert_never_overwrites(store):
    with store.write() as tx:
        tx.insert("note", "a", "lab", {"n": 1})
    with pytest.raises(Denied) as error, store.write() as tx:
        tx.insert("note", "a", "lab", {"n": 2})
    assert (error.value.code, error.value.status) == ("document_exists", 409)
    assert store.get("note", "a", "lab") == {"n": 1}
    # A refused insert inside a larger transaction can be handled without losing the rest.
    with store.write() as tx:
        tx.put("note", "b", "lab", {"n": 1})
        with pytest.raises(Denied):
            tx.insert("note", "a", "lab", {"n": 3})
        tx.put("note", "c", "lab", {"n": 1})
    assert store.get("note", "b", "lab") and store.get("note", "c", "lab")


def test_a_transaction_commits_or_rolls_back_whole(store):
    with pytest.raises(RuntimeError), store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
        with store.write() as inner:
            inner.put("note", "b", "lab", {"n": 2})
        raise RuntimeError("stop")
    assert store.get("note", "a", "lab", required=False) is None
    assert store.get("note", "b", "lab", required=False) is None
    with store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
        tx.delete("note", "a", "lab")
        tx.put("note", "c", "lab", {"n": 3})
        assert tx.get("note", "c", "lab") == {"n": 3}  # a transaction reads its own writes
    assert store.get("note", "a", "lab", required=False) is None
    assert store.get("note", "c", "lab") == {"n": 3}


def test_after_commit_runs_once_and_never_after_a_rollback(store):
    calls = []
    store.after_commit = lambda: calls.append(store.in_transaction)
    with store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
        with store.write() as inner:
            inner.put("note", "b", "lab", {"n": 1})
        assert store.in_transaction and calls == []
    assert calls == [False]
    with pytest.raises(RuntimeError), store.write() as tx:
        tx.put("note", "c", "lab", {"n": 1})
        raise RuntimeError("stop")
    assert calls == [False]
    store.after_commit = None


def test_more_than_100_waiting_reviews_are_all_listed_newest_first(store):
    with store.write() as tx:
        for n in range(130):
            tx.put("review", f"r{n:03}", "lab", {"status": "pending" if n % 2 else "approved"})
        tx.put("review", "elsewhere", "other", {"status": "pending"})
    with store.write() as tx:  # a replaced document keeps its place
        tx.put("review", "r001", "lab", {"status": "pending", "touched": True})
    seen, cursor = [], None
    while True:
        page = store.list_page("review", "lab", status="pending", cursor=cursor)
        assert len(page.keys) <= 50
        seen += page.keys
        if page.cursor is None:
            break
        cursor = page.cursor
    assert seen == [f"r{n:03}" for n in range(129, 0, -2)]
    everything = store.list_page("review", "lab", limit=500)
    assert len(everything.keys) == 130 and everything.cursor is None
    assert store.keys("review", "lab", 3) == ["r129", "r128", "r127"]
    assert store.keys("review", "lab", -1, prefix="r12") == [f"r12{n}" for n in range(9, -1, -1)]


def test_the_queue_and_the_claim(store, tamper):
    with store.write() as tx:
        tx.put("run", "r1", "lab", {"status": "completed"})
        tx.put("run", "r2", "lab", {"status": "awaiting_review"})
        tx.put("run", "r3", "other", {"status": "queued"})
        tx.put("run", "r4", "lab", {"status": "recovering"})
        tx.put("run", "r5", "lab", {"status": "queued", "not_before": "2999-01-01T00:00:00+00:00"})
    assert list(store.queued("lab", ["queued", "recovering"])) == ["r4", "r5"]
    assert list(store.queued_everywhere())[:3] == [("r2", "lab"), ("r3", "other"), ("r4", "lab")]
    now = "2026-12-11T00:00:00+00:00"
    first = store.claim_next("worker-1", now)
    assert first is not None and (first.run_id, first.team) == ("r3", "other")
    assert first.body["status"] == "queued"
    tamper("run", "r4", "lab", '{"status": "recovering", "forged": true}')
    with pytest.raises(Denied) as damaged:
        store.claim_next("worker-1", now)
    assert damaged.value.code == "integrity_failed"
    # Nothing is handed out twice, and r5 is not due yet.
    assert store.claim_next("worker-2", now) is None
    later = store.claim_next("worker-2", "3000-01-01T00:00:00+00:00")
    assert later is not None and later.run_id == "r5"
    # Writing a run again, as a requeue does, makes it claimable again.
    with store.write() as tx:
        tx.put("run", "r3", "other", {"status": "queued", "requeued": True})
    again = store.claim_next("worker-1", now)
    assert again is not None and again.run_id == "r3" and again.body["requeued"]


def test_a_claim_in_a_transaction_that_rolls_back_is_handed_back(store):
    now = "2026-12-11T00:00:00+00:00"
    with store.write() as tx:
        tx.put("run", "r1", "lab", {"status": "queued"})
    with pytest.raises(RuntimeError), store.write():
        claim = store.claim_next("worker-1", now)
        assert claim is not None and claim.run_id == "r1"
        raise RuntimeError("stop before the run is marked running")
    again = store.claim_next("worker-1", now)
    assert again is not None and again.run_id == "r1"


@pytest.mark.parametrize("timed", [False, True])
@pytest.mark.parametrize("rollback", [None, "unrelated", "poll"])
def test_worker_passes_multiple_batches_of_early_hints(store, monkeypatch, timed, rollback):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from workflow_studio_server import due_work
    from workflow_studio_server.runtime import WorkflowRuntime

    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    due = now + timedelta(minutes=10)
    # Exercise the signed recheck even when an index reports eligible rows too soon.
    # Immediate and timed queues can both contain a whole page of these hints.
    count = due_work.BATCH_SIZE * 2
    with store.write() as tx:
        for i in range(count + 1):
            body = {"status": "queued"}
            if timed:
                body["not_before"] = due.isoformat()
            tx.put("run", f"queued-{i}", "lab", body)
    original = store.claim_next
    seen = []

    def optimistic(worker, moment):
        from dataclasses import replace

        claim = original(worker, due.isoformat())
        if claim is None:
            return None
        seen.append(claim.run_id)
        # Simulate an earlier hint than the signed time without changing the store.
        when = now if claim.run_id == f"queued-{count}" else due
        return replace(claim, body={**claim.body, "not_before": when.isoformat()})

    monkeypatch.setattr(store, "claim_next", optimistic)
    owner = SimpleNamespace(
        store=store, hold_clock=lambda: now, _source_due=WorkflowRuntime._source_due
    )
    for start in range(0, count, due_work.BATCH_SIZE):
        with store.write():
            assert WorkflowRuntime._claim(owner) is None
        assert seen == [f"queued-{i}" for i in range(start, start + due_work.BATCH_SIZE)]
        seen.clear()
        if rollback:
            # Neither an unrelated abort nor a failed poll can rewind or advance
            # the last committed page. The failed poll may even find the ready run.
            with pytest.raises(RuntimeError, match="abort"), store.write() as tx:
                if rollback == "unrelated":
                    tx.put("note", "a", "lab", {"n": 1})
                else:
                    WorkflowRuntime._claim(owner)
                raise RuntimeError("abort")
            assert store.schedule.more_claims
            seen.clear()
    with store.write():
        found = WorkflowRuntime._claim(owner)
    assert found is not None and found[:2] == (f"queued-{count}", "lab")
    assert seen == [f"queued-{count}"]
    assert not store.schedule.more_claims
    assert original("later", due.isoformat()).run_id == "queued-0"


def test_checkpoint_storage(store):
    store.put_checkpoint("lab", "run_a", "c1", {"id": "c1"})
    store.put_checkpoint("lab", "run_a", "c2", {"id": "c2"})
    store.put_checkpoint("lab", "run_ab", "c1", {"id": "other"})
    assert list(store.checkpoint_ids("lab", "run_a")) == ["c1", "c2"]
    assert store.get_checkpoint("lab", "run_a", "c2") == {"id": "c2"}
    store.delete_checkpoints("lab", "run_a")
    assert list(store.checkpoint_ids("lab", "run_a")) == []
    assert store.get_checkpoint("lab", "run_ab", "c1") == {"id": "other"}


@pytest.mark.parametrize("text", ["zero\x00char", "half\ud800pair", "\udfff"])
def test_bodies_no_store_can_hold_are_refused_by_name(store, text):
    for body in ({"v": text}, {text: 1}, {"deep": [{"v": [text]}]}):
        with pytest.raises(Denied) as error, store.write() as tx:
            tx.put("note", "bad", "lab", body)
        assert (error.value.code, error.value.status) == ("body_refused", 422)
    assert store.get("note", "bad", "lab", required=False) is None


def test_rows_scan_every_document_in_order(store):
    with store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
        tx.put("other", "b", "lab", {"n": 1})
    kinds = [row[0] for row in store.rows()]
    assert kinds.index("note") < kinds.index("other")
    assert [row[:3] for row in store.rows("note")] == [("note", "a", "lab")]


def test_the_lease_and_the_schema_number(store):
    assert store.lease.held and store.lease.retry_after_seconds() >= 1
    assert store.schema_number() >= 1


# Record shapes (AR-26). Fixtures: ``reopen(shapes)`` reopens with a registry; ``raw``
# returns a row's stored text; ``resign(kind, key, team, stored)`` stores a body with a valid
# check, as only a store's own writer could.


class Shapes:
    """``note`` at ``current``, readable to ``readable``; shape 1 notes gain ``size``."""

    def __init__(self, current, readable):
        from workflow_studio_server.store.interface import KindShape

        self.note = KindShape(current=current, readable=readable)
        self.upgraded = []

    def of(self, kind):
        from workflow_studio_server.store.interface import KindShape

        return self.note if kind == "note" else KindShape()

    def upgrade(self, kind, shape, body):
        self.upgraded.append((kind, shape))
        assert (kind, shape) == ("note", 1)
        return {**body, "size": len(body["text"])}


def test_a_first_shape_body_is_stored_exactly_as_given(store, raw):
    from workflow_studio_server.contracts import encoded

    body = {"text": "short", "n": 1}
    with store.write() as tx:
        tx.put("note", "legacy", "lab", body)
    assert raw("note", "legacy", "lab") == encoded(body)
    assert store.shape("note", "legacy", "lab") == 1 and store.shape("note", "x", "lab") is None


def test_a_product_body_may_not_carry_the_shape_key(store):
    with pytest.raises(Denied) as error, store.write() as tx:
        tx.put("note", "bad", "lab", {"$shape": 2, "text": "x"})
    assert (error.value.code, error.value.status) == ("body_refused", 422)


def test_older_shapes_are_upgraded_on_read_and_the_current_one_is_written(store, reopen, raw):
    with store.write() as tx:
        tx.put("note", "old", "lab", {"text": "abc"})
    shapes = Shapes(current=2, readable=2)
    newer = reopen(shapes)
    assert newer.get("note", "old", "lab") == {"text": "abc", "size": 3}
    assert newer.shape("note", "old", "lab") == 1 and shapes.upgraded == [("note", 1)]
    with newer.write() as tx:
        tx.put("note", "new", "lab", {"text": "abcd", "size": 4})
    assert '"$shape":2' in raw("note", "new", "lab").replace(" ", "")
    assert newer.get("note", "new", "lab") == {"text": "abcd", "size": 4}  # no $shape
    assert newer.signed("note", "new", "lab")[0] == {"text": "abcd", "size": 4}
    assert newer.shape("note", "new", "lab") == 2


def test_an_old_reader_refuses_a_newer_shape_and_never_returns_it_raw(store, reopen):
    newer = reopen(Shapes(current=2, readable=2))
    with newer.write() as tx:
        tx.put("note", "new", "lab", {"text": "abcd", "size": 4})
    older = reopen(None)  # the build before: every kind at shape 1
    for read in (
        lambda: older.get("note", "new", "lab"),
        lambda: older.signed("note", "new", "lab"),
    ):
        with pytest.raises(Denied) as refused:
            read()
        assert (refused.value.code, refused.value.status) == ("shape_unsupported", 409)
    assert older.shape("note", "new", "lab") == 2


def test_a_reader_taught_the_next_shape_reads_it_and_still_writes_the_current(store, reopen, raw):
    newer = reopen(Shapes(current=2, readable=2))
    with newer.write() as tx:
        tx.put("note", "new", "lab", {"text": "abcd", "size": 4})
    teaching = reopen(Shapes(current=1, readable=2))  # release one of two
    assert teaching.get("note", "new", "lab") == {"text": "abcd", "size": 4}
    with teaching.write() as tx:
        tx.put("note", "again", "lab", {"text": "x"})
    assert "$shape" not in raw("note", "again", "lab")


@pytest.mark.parametrize("bad", [1, 0, -2, "2", 2.0, None, [2], True])
def test_a_malformed_stored_shape_is_an_integrity_failure(store, resign, bad):
    resign("note", "odd", "lab", {"$shape": bad, "text": "x"})
    for read in (
        lambda: store.get("note", "odd", "lab"),
        lambda: store.shape("note", "odd", "lab"),
    ):
        with pytest.raises(Denied) as refused:
            read()
        assert refused.value.code == "integrity_failed"


def test_the_check_is_verified_before_the_shape_is_read(store, tamper):
    with store.write() as tx:
        tx.put("note", "n", "lab", {"text": "x"})
    tamper("note", "n", "lab", '{"$shape": 99, "text": "x"}')
    with pytest.raises(Denied) as refused:
        store.get("note", "n", "lab")
    assert refused.value.code == "integrity_failed"
