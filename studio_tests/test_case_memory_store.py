"""Exercise the transient store through the shared storage contract."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from workflow_studio_server.contracts import Denied
from workflow_studio_server.interfaces.storage import Store
from workflow_studio_server.store.memory import MemoryStore


@pytest.fixture
def store():
    store: Store = MemoryStore()
    try:
        yield store
    finally:
        store.close()


def test_documents_are_signed_isolated_and_rolled_back(store):
    with store.write() as transaction:
        transaction.insert("run", "first", "example", {"status": "queued"})
    with pytest.raises(Denied) as refusal, store.write() as transaction:
        transaction.put("run", "first", "example", {"status": "completed"})
        transaction.insert("run", "first", "example", {"status": "queued"})
    assert refusal.value.code == "document_exists"
    assert store.get("run", "first", "example") == {"status": "queued"}
    assert store.get("run", "first", "other", required=False) is None
    connection = store.connection
    with connection:
        connection.execute("UPDATE documents SET body = '{}' WHERE kind='run'")
    with pytest.raises(Denied) as refusal:
        store.get("run", "first", "example")
    assert refusal.value.code == "integrity_failed"


@pytest.mark.parametrize("body", [{"text": "\x00"}, {"text": "\ud800"}, {"\x00": "key"}])
def test_refuses_bodies_incompatible_with_persistent_stores(store, body):
    with pytest.raises(Denied) as refusal, store.write() as transaction:
        transaction.insert("run", "invalid", "example", body)
    assert refusal.value.code == "body_refused"


def test_status_paging_checkpoints_and_lease(store):
    assert store.lease.held and store.schema_number() >= 1
    with store.write() as transaction:
        for sequence in range(103):
            transaction.put("review", str(sequence), "example", {"status": "waiting"})
        transaction.put("review", "closed", "example", {"status": "closed"})
    keys, cursor = [], None
    while True:
        page = store.list_page("review", "example", status="waiting", cursor=cursor)
        keys.extend(page.keys)
        cursor = page.cursor
        if cursor is None:
            break
    assert keys == [str(sequence) for sequence in reversed(range(103))]
    store.put_checkpoint("example", "run", "a", {"checkpoint": "A"})
    store.put_checkpoint("example", "run", "b", {"checkpoint": "B"})
    assert store.checkpoint_ids("example", "run") == ("a", "b")
    assert store.get_checkpoint("example", "run", "b") == {"checkpoint": "B"}
    store.delete_checkpoints("example", "run")
    assert store.checkpoint_ids("example", "run") == ()
    store.close()
    assert not store.lease.held


def test_claim_is_atomic_and_skips_a_future_run(store):
    with store.write() as transaction:
        transaction.put("run", "later", "example", {"status": "queued", "not_before": "2027"})
        transaction.put("run", "ready", "example", {"status": "recovering"})
    assert list(store.queued("example", ("queued", "recovering"))) == ["later", "ready"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(lambda worker: store.claim_next(worker, "2026"), "abcd"))
    assert [claim.run_id for claim in claims if claim] == ["ready"]
    assert list(store.queued("example", ("queued",))) == ["later"]
