"""Audit seeks use the canonical sequence across both kinds and only one workspace."""

from contextlib import closing
from itertools import islice

import pytest
from workflow_studio_server import recording
from workflow_studio_server.contracts import Denied, digest
from workflow_studio_server.runtime import Studio
from workflow_studio_server.store import SQLiteStore, migrate
from workflow_studio_server.store.memory import MemoryStore
from workflow_studio_server.store.postgres import PostgresStore
from workflow_studio_server.store.testing import connection


@pytest.fixture(params=["sqlite", "memory"])
def store(request, tmp_path):
    with closing(
        MemoryStore()
        if request.param == "memory"
        else SQLiteStore(tmp_path / "index.sqlite", key=bytes(range(32)))
    ) as opened:
        yield opened


def _database(store):
    return store.connection if isinstance(store, MemoryStore) else connection(store)


def test_mixed_journal_seeks_are_indexed_and_verify_each_row(store):
    team = "lab"
    with store.write() as tx:
        for n in (3, 1, 4, 2):
            kind = "audit_access" if n % 2 == 0 else "security_audit"
            tx.insert(kind, recording.entry_id(n), team, {"sequence": n})
        tx.insert("note", recording.entry_id(6), team, {})
        tx.insert("audit_access", recording.entry_id(5), "other", {})
        tx.insert("security_audit", "legacy", team, {})
    db = _database(store)
    queries = []
    db.set_trace_callback(queries.append)
    try:
        assert store.journal_head(team) == ("audit_access", recording.entry_id(4))
        page = store.journal_range(
            team, after=recording.entry_id(1), before=recording.entry_id(4), limit=2
        )
        assert [(kind, body["sequence"]) for kind, _, body in page] == [
            ("audit_access", 2),
            ("security_audit", 3),
        ]
        newest = store.journal_range(team, reverse=True, limit=2)
        assert [row[2]["sequence"] for row in newest] == [4, 3]
    finally:
        db.set_trace_callback(None)
    assert len(queries) == 3
    for query in queries:
        plan = str(db.execute("EXPLAIN QUERY PLAN " + query).fetchall())
        assert "documents_journal" in plan and "SEARCH" in plan
        assert "TEMP B-TREE" not in plan
    assert store.journal_count(team) == 5  # Count malformed keys too.
    assert set(store.journal_teams()) == {"lab", "other"}
    assert store.journal_head("absent") is None
    with db:
        db.execute("UPDATE documents SET body='{}' WHERE id=?", (recording.entry_id(2),))
    with pytest.raises(Denied, match="integrity_failed"):
        store.journal_range(team, limit=2)


def test_postgres_schema_and_query_use_same_byte_order_and_seek(monkeypatch):
    import threading

    migrations = migrate.load()
    journal = next(migration for migration in migrations if migration.number == 2)
    assert all(migration.oldest_supported == 1 for migration in migrations)
    sql = journal.sql
    assert 'id COLLATE "C"' in sql and "documents_journal" in sql
    assert all(q.startswith("CREATE INDEX") for q in migrate._statements(sql))
    store = object.__new__(PostgresStore)
    store.lock = threading.RLock()
    calls = []

    def execute(statement, **params):
        calls.append((statement, params))
        return []

    monkeypatch.setattr(store, "_run", execute)
    assert store.journal_head("lab") is None
    assert store.journal_range("lab", after=recording.entry_id(7), limit=3) == []
    for query, params in calls:
        assert params["team"] == "lab"
        assert 'id COLLATE "C"' in query
        assert "'security_audit'" in query and "'audit_access'" in query
        assert "LIMIT" in query and "OFFSET" not in query
    assert "DESC" in calls[0][0]
    assert recording.entry_id(7) in calls[1][1].values()


def append(service, n, team="lab"):
    body = {"n": n}
    return recording.change(
        service,
        team,
        "studio",
        "change_roles" if n % 2 else "grant",
        "principal",
        "test",
        digest(body),
        recording.Change("principal", "test", body),
    )


def _no_scan(*args, **kwargs):
    pytest.fail("an audit seek must not enumerate document keys or rows")


def test_append_catchup_and_verification_stream_bounded_pages(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "journal.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        store = service.store
        monkeypatch.setattr(store, "keys", _no_scan)
        monkeypatch.setattr(store, "rows", _no_scan)
        pages = []
        original = store.journal_range

        def read(team, **kwargs):
            assert 0 < kwargs["limit"] <= 100
            pages.append(kwargs["limit"])
            return original(team, **kwargs)

        monkeypatch.setattr(store, "journal_range", read)
        with service.joined():
            for n in range(1, 224):
                append(service, n)
            append(service, 1, "other")
        assert chain.tail("lab")["sequence"] == 223
        assert not pages
        assert [e["sequence"] for e in islice(chain.reverse_entries("lab", 202), 2)] == [
            201,
            200,
        ]
        assert len(pages) == 1
        assert [e["sequence"] for e in chain.entries("lab", 99, 3)] == [100, 101, 102]
        assert chain.verify("lab") == {"status": "ok", "sequence": 223}
        chain.flush(heartbeat=True)
        assert chain.anchors.head(service._store_id, "lab") == chain.tail("lab")
        assert chain.anchors.head(service._store_id, "other")["sequence"] == 1
        assert chain.verify("lab", incremental=True)["status"] == "ok"


@pytest.mark.parametrize("damage", ["missing", "collision", "alias", "wrong_kind", "signature"])
def test_gap_or_duplicate_at_seek_boundary_is_never_skipped(tmp_path, damage):
    with closing(Studio(tmp_path / "journal.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        with service.joined():
            for n in range(1, 105):
                append(service, n)
        key = recording.entry_id(100)
        body = service.get("security_audit", key, "lab")
        with service.store.write() as tx:
            if damage in {"missing", "wrong_kind"}:
                tx.delete("security_audit", key, "lab")
            if damage in {"wrong_kind", "collision"}:
                tx.insert("audit_access", key, "lab", body)
            if damage == "alias":
                tx.insert("security_audit", "seq_100", "lab", body)
            if damage == "signature":
                connection(service).execute("UPDATE documents SET body='{}' WHERE id=?", (key,))
        assert chain.verify("lab")["status"] == "integrity_failed"
        chain.flush()
        head = chain.anchors.head(service._store_id, "lab")
        assert head is None or head["sequence"] < (105 if damage == "alias" else 100)


def test_incremental_verification_rejects_gap_before_saved_boundary(tmp_path):
    with closing(Studio(tmp_path / "journal.sqlite", fixtures=False)) as service:
        with service.joined():
            for n in range(1, 5):
                append(service, n)
        assert service.audit_chain.verify("lab")["status"] == "ok"
        with service.store.write() as tx:
            tx.delete("security_audit", recording.entry_id(2), "lab")
            append(service, 5)
        assert service.audit_chain.verify("lab", incremental=True)["status"] == "integrity_failed"


def test_journal_benchmark_exercises_gap_anchor_retention_restore_and_cleanup(tmp_path):
    from scripts.benchmark_audit_journal import measure

    result = measure(251, tmp_path)
    assert result["size"] == 251
    assert result["anchored"] == 251
    assert result["gap"] == "integrity_failed"
    assert result["retained"] and result["restored"]
    assert 0 < result["retention_tx_ms"] <= result["retention_s"] * 1000 + 1
    assert 0 < result["retention_max_lock_ms"] <= result["retention_total_lock_ms"]
    assert result["retention_total_lock_ms"] <= result["retention_s"] * 1000 + 1
    assert result["rss_mib"] > 0 and result["append_p95_ms"] > 0
    assert not list(tmp_path.iterdir())


def test_restore_fetches_only_bounded_anchor_pages(tmp_path, monkeypatch):
    import shutil

    original, backup = tmp_path / "original.sqlite", tmp_path / "backup.sqlite"
    with closing(Studio(original, fixtures=False)) as service:
        append(service, 1)
    shutil.copyfile(original, backup)
    with closing(Studio(original, fixtures=False)) as service:
        with service.joined():
            for n in range(2, 210):
                append(service, n)
    shutil.copyfile(backup, original)
    with closing(Studio(original, fixtures=False)) as restored:
        chain = restored.audit_chain
        read = chain.anchors.after

        def checked(store_id, team, sequence, limit=-1):
            assert 0 < limit <= 100
            return read(store_id, team, sequence, limit)

        monkeypatch.setattr(chain.anchors, "after", checked)
        report = chain.reconcile("lab", "owner", authorized=True)
        assert [row["sequence"] for row in report["lost"]] == list(range(2, 210))
        assert chain.verify("lab") == {"status": "ok", "sequence": 210}
        assert restored.get("principal", "test", "lab") == {"n": 1}


def test_bad_signature_reports_the_actual_position_inside_a_page(tmp_path):
    with closing(Studio(tmp_path / "bad-row.sqlite", fixtures=False)) as service:
        with service.joined():
            for n in range(1, 151):
                append(service, n)
        connection(service).execute(
            "UPDATE documents SET body='{}' WHERE kind='audit_access' AND id=?",
            (recording.entry_id(137),),
        )
        assert service.audit_chain.verify("lab") == {
            "status": "integrity_failed",
            "sequence": 137,
            "reason": "audit_record",
        }


def test_duplicate_cannot_mask_an_older_gap_during_incremental_verification(tmp_path):
    with closing(Studio(tmp_path / "gap.sqlite", fixtures=False)) as service:
        with service.joined():
            for n in range(1, 5):
                append(service, n)
        assert service.audit_chain.verify("lab")["status"] == "ok"
        with service.store.write() as tx:
            tx.delete("security_audit", recording.entry_id(2), "lab")
            key = recording.entry_id(1)
            tx.insert("security_audit", key, "lab", service.get("audit_access", key, "lab"))
        assert service.audit_chain.verify("lab", incremental=True)["status"] == "integrity_failed"


@pytest.mark.parametrize("failure", ["head", "send", "heartbeat"])
def test_startup_retry_without_a_new_write_does_not_skip_later_workspaces(
    tmp_path, monkeypatch, failure
):
    with closing(Studio(tmp_path / "startup.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        for team in ("alpha", "beta"):
            append(service, 1, team)
        if failure == "heartbeat":
            chain.flush()
        # On startup the in-memory notification set is empty.
        chain.pending.clear()
        sent = []
        original_send, original_head = chain.anchors.send, chain.anchors.head

        def checked_head(store, team):
            if team == "alpha" and failure == "head":
                raise OSError("temporary read outage")
            return original_head(store, team)

        def send(store, team, entry, at):
            if team == "alpha" and failure != "head":
                raise OSError("temporary delivery outage")
            sent.append((team, entry["sequence"]))
            original_send(store, team, entry, at)

        with monkeypatch.context() as patch:
            patch.setattr(chain.anchors, "head", checked_head)
            patch.setattr(chain.anchors, "send", send)
            chain.flush(heartbeat=True)
        assert chain.pending == {"alpha"}
        assert sent == [("beta", 1)]
        assert chain.anchor_failures == 1
        monkeypatch.setattr(
            chain.anchors,
            "send",
            lambda *args: sent.append((args[1], args[2]["sequence"])) or original_send(*args),
        )
        chain.flush()  # The 30-second retry path, no heartbeat or intervening writes.
        assert sent == [("beta", 1), ("alpha", 1)]
        assert not chain.pending
        for team in ("alpha", "beta"):
            assert chain.anchors.head(service._store_id, team) == chain.tail(team)


def test_team_discovery_outage_does_not_suppress_local_anchor_catchup(tmp_path, monkeypatch):
    with closing(Studio(tmp_path / "outage.sqlite", fixtures=False)) as service:
        chain = service.audit_chain
        append(service, 1)
        chain.pending.clear()

        def offline(*args):
            raise OSError("temporary team discovery outage")

        with monkeypatch.context() as patch:
            patch.setattr(chain.anchors, "teams", offline)
            chain.flush(heartbeat=True)
        assert chain.anchors.head(service._store_id, "lab") == chain.tail("lab")
        assert chain.anchor_failures == 1
        found = []
        monkeypatch.setattr(chain.anchors, "teams", lambda store: found.append(store) or [])
        chain.flush()
        assert found == [service._store_id]
        chain.flush()
        assert len(found) == 1
