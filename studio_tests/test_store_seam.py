"""Lane 7B1: the storage seam (06-SPECS section 2.1).

The scan of item 1, the SQLite store against the storage interface, and the proof of item 4:
a process stopped between a review decision and the requeue of its run leaves neither.
"""

import ast
import re
import textwrap
from pathlib import Path

import pytest
from workflow_studio_sdk import DecisionRequest
from workflow_studio_server import reviews
from workflow_studio_server.contracts import Denied
from workflow_studio_server.store import SQLiteStore, StoreInUse
from workflow_studio_server.store.testing import connection

from studio_tests.security_fixtures import publish_active
from studio_tests.test_reviews import workflow

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "packages/workflow-studio-server/src/workflow_studio_server"
STORE = SERVER / "store"
KEY = bytes(range(32))
DRIVERS = {"sqlite3", "psycopg", "psycopg2", "psycopg_pool", "asyncpg", "sqlalchemy"}
# Uppercase SQL shapes. Prose in docstrings does not match them.
SQL = re.compile(
    r"\bSELECT\b.+\bFROM\b|\bINSERT\s+(OR\s+\w+\s+)?INTO\b|\bUPDATE\s+\w+\s+SET\b"
    r"|\bDELETE\s+FROM\b|\b(CREATE|DROP|ALTER)\s+(TABLE|INDEX|TRIGGER|VIEW)\b"
    r"|\bBEGIN\s+(IMMEDIATE|EXCLUSIVE|DEFERRED|TRANSACTION)\b|\bPRAGMA\s+\w+|\bCOMMIT\b|\bROLLBACK\b",
    re.DOTALL,
)
HANDLE_ATTRIBUTES = {"db", "_db", "conn", "executescript", "in_transaction", "total_changes"}


def _offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found = []
    for node in ast.walk(tree):
        where = f"{path.name}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.Import):
            found += [
                f"{where} imports {a.name}" for a in node.names if a.name.split(".")[0] in DRIVERS
            ]
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in DRIVERS:
                found.append(f"{where} imports {node.module}")
        elif isinstance(node, ast.Attribute) and node.attr in HANDLE_ATTRIBUTES:
            found.append(f"{where} reaches .{node.attr}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if SQL.search(node.value):
                found.append(f"{where} holds SQL")
    return found


def test_no_server_module_outside_the_store_runs_sql_or_holds_a_handle():
    modules = [p for p in SERVER.rglob("*.py") if STORE not in p.parents]
    assert len(modules) > 40
    offences = [offence for path in modules for offence in _offences(path)]
    assert offences == []


def test_the_scan_finds_what_it_forbids(tmp_path):
    planted = tmp_path / "planted.py"
    planted.write_text(
        textwrap.dedent(
            """
            import sqlite3
            from psycopg import connect

            def leak(service):
                service.db.execute("SELECT body FROM documents WHERE kind=?", ("run",))
            """
        )
    )
    found = _offences(planted)
    assert any("imports sqlite3" in item for item in found)
    assert any("imports psycopg" in item for item in found)
    assert any("reaches .db" in item for item in found)
    assert any("holds SQL" in item for item in found)


def test_the_store_package_is_the_only_holder_of_the_driver():
    assert any(_offences(path) for path in STORE.glob("*.py"))


# The SQLite store against the interface -------------------------------------------------


@pytest.fixture
def store(tmp_path):
    opened = SQLiteStore(tmp_path / "store.sqlite", key=KEY)
    yield opened
    opened.close()


def test_signed_documents_verify_and_refuse_tampering(store):
    with store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
    assert store.get("note", "a", "lab") == {"n": 1}
    assert store.get("note", "b", "lab", required=False) is None
    with pytest.raises(Denied) as missing:
        store.get("note", "b", "lab")
    assert (missing.value.code, missing.value.status) == ("unavailable", 404)
    connection(store).execute("UPDATE documents SET body='{\"n\": 2}' WHERE id='a'")
    with pytest.raises(Denied) as damaged:
        store.get("note", "a", "lab")
    assert (damaged.value.code, damaged.value.status) == ("integrity_failed", 409)


def test_insert_never_overwrites(store):
    with store.write() as tx:
        tx.insert("note", "a", "lab", {"n": 1})
    with pytest.raises(Denied) as error, store.write() as tx:
        tx.insert("note", "a", "lab", {"n": 2})
    assert error.value.code == "document_exists"
    assert store.get("note", "a", "lab") == {"n": 1}


def test_a_transaction_commits_or_rolls_back_whole(store):
    with pytest.raises(RuntimeError), store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
        with store.write() as inner:  # joins the open transaction
            inner.put("note", "b", "lab", {"n": 2})
        raise RuntimeError("stop")
    assert store.get("note", "a", "lab", required=False) is None
    assert store.get("note", "b", "lab", required=False) is None
    with store.write() as tx:
        tx.put("note", "a", "lab", {"n": 1})
        tx.delete("note", "a", "lab")
        tx.put("note", "c", "lab", {"n": 3})
    assert store.get("note", "a", "lab", required=False) is None
    assert store.get("note", "c", "lab") == {"n": 3}


def test_pages_list_everything_newest_first(store):
    with store.write() as tx:
        for n in range(120):
            tx.put("review", f"r{n:03}", "lab", {"status": "pending" if n % 2 else "approved"})
        tx.put("review", "elsewhere", "other", {"status": "pending"})
    seen, cursor = [], None
    while True:
        page = store.list_page("review", "lab", status="pending", cursor=cursor)
        assert len(page.keys) <= 50
        seen += page.keys
        cursor = page.cursor
        if cursor is None:
            break
    assert seen == [f"r{n:03}" for n in range(119, 0, -2)]
    assert len(seen) == 60
    everything = store.list_page("review", "lab", limit=200)
    assert len(everything.keys) == 120 and everything.cursor is None


def test_the_queue_and_the_claim(store):
    with store.write() as tx:
        tx.put("run", "r1", "lab", {"status": "completed"})
        tx.put("run", "r2", "lab", {"status": "awaiting_review"})
        tx.put("run", "r3", "other", {"status": "queued"})
        tx.put("run", "r4", "lab", {"status": "recovering"})
    assert list(store.queued("lab", ["queued", "recovering"])) == ["r4"]
    assert list(store.queued_everywhere()) == [("r2", "lab"), ("r3", "other"), ("r4", "lab")]
    claim = store.claim_next("worker-1", "2026-12-11T00:00:00+00:00")
    assert claim is not None and (claim.run_id, claim.team) == ("r3", "other")
    # A damaged row is skipped by the claim but still counted in the queue.
    connection(store).execute("UPDATE documents SET body='{' WHERE id='r3'")
    assert ("r3", "other") in list(store.queued_everywhere())
    claim = store.claim_next("worker-1", "2026-12-11T00:00:00+00:00")
    assert claim is not None and claim.run_id == "r4"


def test_checkpoint_storage(store):
    store.put_checkpoint("lab", "run_a", "c1", {"id": "c1"})
    store.put_checkpoint("lab", "run_a", "c2", {"id": "c2"})
    store.put_checkpoint("lab", "run_ab", "c1", {"id": "other"})
    assert list(store.checkpoint_ids("lab", "run_a")) == ["c1", "c2"]
    assert store.get_checkpoint("lab", "run_a", "c2") == {"id": "c2"}
    store.delete_checkpoints("lab", "run_a")
    assert list(store.checkpoint_ids("lab", "run_a")) == []
    assert store.get_checkpoint("lab", "run_ab", "c1") == {"id": "other"}


def test_the_lease_is_the_file_lock(tmp_path, store):
    assert store.lease.held and store.schema_number() == 1
    path = tmp_path / "store.sqlite"
    with pytest.raises(StoreInUse):
        SQLiteStore(path, key=KEY)
    store.close()
    assert not store.lease.held
    reopened = SQLiteStore(path, key=KEY)
    reopened.close()


# Item 4: a decision and its requeue are one transaction ---------------------------------


class _Stopped(BaseException):
    """The process stops: nothing after this point runs."""


def test_stopping_between_a_decision_and_its_requeue_leaves_neither(tmp_path, monkeypatch):
    from workflow_studio_server.runtime import Studio

    path = tmp_path / "decision.sqlite"
    studio = Studio(path)
    spec = workflow()
    studio.save("lab", spec, 0)
    release = publish_active(studio, "lab", spec.id, 1)["id"]
    run = studio.submit("lab", release, {"case_id": "CASE-1042"}, "decision-crash")
    assert studio.work_next()
    assert studio.get("run", run["id"], "lab")["status"] == "awaiting_review"
    saved = reviews.ReviewRecord.model_validate(studio.items("review", "lab")[0])
    studio.close()

    studio = Studio(path)
    original = SQLiteStore._write
    anchored_before = studio.audit_chain.anchors.head(studio._store_id, "lab")

    def write(self, kind, key, team, body, **options):
        if kind == "run" and body.get("status") == "queued":
            # Stop after the decision is written and before the requeue. Closing the
            # connection with the transaction open leaves the file as a killed process
            # would: the last commit.
            self.closed = True
            self._db.close()
            self._lock_file.close()
            raise _Stopped
        original(self, kind, key, team, body, **options)

    monkeypatch.setattr(SQLiteStore, "_write", write)
    request = DecisionRequest(
        packet_digest=saved.packet_digest,
        decision="approve",
        reason="Checked the synthetic proposal and source evidence.",
        idempotency_key="decision-crash-001",
    )
    with pytest.raises(BaseException) as stopped:
        reviews.decide(studio, "lab", "reviewer", saved.packet.id, request)
    assert isinstance(stopped.value, _Stopped) or isinstance(stopped.value.__context__, _Stopped)
    assert studio.audit_chain.anchors.head(studio._store_id, "lab") == anchored_before
    monkeypatch.setattr(SQLiteStore, "_write", original)
    studio.close()

    studio = Studio(path)
    try:
        review = studio.items("review", "lab")[0]
        assert review["status"] == "pending" and review["decision"] is None
        assert studio.get("run", run["id"], "lab")["status"] == "awaiting_review"
        assert studio.audit_chain.tail("lab") == anchored_before
        assert studio.audit_chain.verify("lab")["status"] == "ok"
        # The decision can still be made once, and the run then completes.
        request = DecisionRequest(
            packet_digest=saved.packet_digest,
            decision="approve",
            reason="Checked the synthetic proposal and source evidence.",
            idempotency_key="decision-after-crash",
        )
        reviews.decide(studio, "lab", "reviewer", saved.packet.id, request)
        assert studio.get("run", run["id"], "lab")["status"] == "queued"
        assert studio.work_next()
        assert studio.view("lab", run["id"])["status"] == "completed"
    finally:
        studio.close()


# The studio.db name kept for tests written before the store (studio_tests/conftest.py).


def test_the_legacy_handle_has_the_server_s_transaction_semantics(tmp_path):
    from workflow_studio_server.runtime import Studio

    studio = Studio(tmp_path / "legacy.sqlite")
    try:
        assert not studio.db.in_transaction
        before = studio.db.total_changes
        with pytest.raises(RuntimeError), studio.db:
            assert studio.db.in_transaction  # BEGIN IMMEDIATE, as the server's writes
            studio.db.execute("UPDATE documents SET body=body WHERE kind='principal'")
            studio.put("note", "inside", "lab", {"n": 1})  # joins the same transaction
            raise RuntimeError("stop")
        assert not studio.db.in_transaction
        assert studio.get("note", "inside", "lab", required=False) is None  # rolled back
        with studio.db:
            studio.put("note", "kept", "lab", {"n": 1})
        assert studio.get("note", "kept", "lab") == {"n": 1}
        # The counter is the server's own connection's, so a test that expects no write
        # sees every write the server makes.
        assert studio.db.total_changes > before
        changes = studio.db.total_changes
        studio.put("note", "kept", "lab", {"n": 2})
        assert studio.db.total_changes == changes + 1
    finally:
        studio.close()
