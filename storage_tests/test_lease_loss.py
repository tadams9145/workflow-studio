"""Losing the PostgreSQL lease stops this process (06-SPECS 2.2 item 6). Synthetic only.

The connection is a stand-in that answers the few statements the store sends and can be
cut, so these run in the guarded suite with no server and no network. The real-server
proof is pg_contract.py's cut-connection tests.
"""

import signal

import pytest
from workflow_studio_server import hosted
from workflow_studio_server.contracts import Denied
from workflow_studio_server.store import IDENTITY, postgres
from workflow_studio_server.store import sqlite as sqlite_store

KEY = bytes(range(32))


class Cut(OSError):
    """The server is gone; the connection cannot be used again."""


class StandInConnection:
    def __init__(self):
        self.rows, self.dead, self.closed, self.statements = {}, False, False, []

    def run(self, statement, **params):
        if self.dead or self.closed:
            raise Cut("connection lost")
        self.statements.append(statement.split()[0])
        if "FROM studio_schema" in statement:
            return [[postgres.SCHEMA_NUMBER, 1]]
        if "pg_try_advisory_lock" in statement or "pg_advisory_unlock" in statement:
            return [[True]]
        if statement.startswith("SELECT body, digest FROM documents"):
            row = self.rows.get((params["kind"], params["key"], params["team"]))
            return [list(row)] if row else []
        if statement.startswith("SELECT 1 FROM documents"):
            return [[1]] if self.rows else []
        if statement.startswith("INSERT INTO documents"):
            self.rows[(params["kind"], params["key"], params["team"])] = (
                params["body"],
                params["digest"],
            )
        return []

    def close(self):
        self.closed = True


@pytest.fixture
def stand_in(monkeypatch):
    connection = StandInConnection()
    monkeypatch.setattr(postgres, "connect", lambda *_args, **_kwargs: connection)
    monkeypatch.setattr(postgres, "_connection_lost", lambda error: isinstance(error, Cut))
    return connection


def test_a_lost_writer_connection_calls_the_stop_hook_once_and_writes_nothing_more(stand_in):
    stops = []
    store = postgres.PostgresStore(
        "postgresql://studio@db.example.test/studio", key=KEY, on_lease_lost=lambda: stops.append(1)
    )
    with store.write() as tx:
        tx.put("note", "kept", "lab", {"n": 1})
    assert store.lease.held and stops == []
    stand_in.dead = True
    with pytest.raises(postgres.LeaseLost), store.write() as tx:
        tx.put("note", "lost", "lab", {"n": 1})
    assert stops == [1] and stand_in.closed and not store.lease.held
    # The process now refuses every write until it stops; it never reconnects.
    with pytest.raises(Denied) as refused, store.write() as tx:
        tx.put("note", "later", "lab", {"n": 1})
    assert (refused.value.code, refused.value.status) == ("not_writer", 503)
    assert stops == [1]


def test_a_stop_hook_that_fails_still_reports_the_lost_lease(stand_in):
    def broken():
        raise RuntimeError("synthetic hook failure")

    store = postgres.PostgresStore(
        "postgresql://studio@db.example.test/studio", key=KEY, on_lease_lost=broken
    )
    stand_in.dead = True
    with pytest.raises(postgres.LeaseLost), store.write() as tx:
        tx.put("note", "lost", "lab", {"n": 1})


def test_hosted_start_up_hands_the_store_the_process_stop(monkeypatch, tmp_path):
    handed = {}

    class Recorded:
        def __init__(self, url, **options):
            handed.update(options)
            raise postgres.StoreUnavailable("recorded")

    monkeypatch.setattr(postgres, "PostgresStore", Recorded)
    config = hosted.load_config(
        {
            "STUDIO_DATABASE_URL": "postgresql://db.example.test/studio",
            "STUDIO_AUDIT_ANCHOR_FILE": str(tmp_path / "anchors.sqlite"),
        }
    )
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", KEY.hex())
    with pytest.raises(postgres.StoreUnavailable):
        hosted.open_service(config, tmp_path)
    assert handed["on_lease_lost"] is hosted.stop_after_lease_loss
    injected = lambda: None  # noqa: E731
    with pytest.raises(postgres.StoreUnavailable):
        hosted.open_service(config, tmp_path, on_lease_lost=injected)
    assert handed["on_lease_lost"] is injected


def test_the_process_stop_is_the_platform_s_own_stop_signal(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(hosted.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    hosted.stop_after_lease_loss()
    assert sent == [(hosted.os.getpid(), signal.SIGTERM)]
    assert capsys.readouterr().out.startswith("lease_lost: ")


def test_sqlite_keeps_its_single_writer(tmp_path):
    first = sqlite_store.SQLiteStore(tmp_path / "one.sqlite", key=KEY)
    try:
        assert first.lease.held
        with pytest.raises(sqlite_store.StoreInUse):
            sqlite_store.SQLiteStore(tmp_path / "one.sqlite", key=KEY)
    finally:
        first.close()
    assert not first.lease.held


# Audit anchors for a PostgreSQL store (06-SPECS 5 item 4). Production sends them to the
# monitoring workspace, which this build does not have, so production does not start at
# all. Development and test keep a local journal; it must fail closed when it cannot serve.


def _entry(sequence, previous="0" * 64):
    return {"sequence": sequence, "hash": f"{sequence:064x}", "previous_hash": previous}


def test_without_an_anchor_journal_a_postgresql_store_does_not_serve_anchors(stand_in):
    store = postgres.PostgresStore("postgresql://studio@db.example.test/studio", key=KEY)
    with pytest.raises(postgres.StoreUnavailable):
        store.open_anchors()


def test_a_local_journal_outlives_the_process_and_belongs_to_one_database(monkeypatch, tmp_path):
    from workflow_studio_server.store.sqlite_anchors import LocalAnchors

    journal = tmp_path / "anchors.sqlite"
    first_connection = StandInConnection()
    monkeypatch.setattr(postgres, "_connection_lost", lambda error: isinstance(error, Cut))
    monkeypatch.setattr(postgres, "connect", lambda *_a, **_k: first_connection)
    first = postgres.PostgresStore(
        "postgresql://studio@db.example.test/studio", key=KEY, anchor_file=journal
    )
    first_id = first.get(*IDENTITY)["id"]
    anchors = first.open_anchors()
    anchors.send(first_id, "lab", _entry(1), "2026-12-11T00:00:00+00:00")
    anchors.close()
    # A restarted process reads the same head back.
    again = LocalAnchors(journal)
    assert again.head(first_id, "lab") == _entry(1)
    again.close()
    # A different database, pointed at the same journal, is refused rather than mixed in.
    monkeypatch.setattr(postgres, "connect", lambda *_a, **_k: StandInConnection())
    other = postgres.PostgresStore(
        "postgresql://studio@db.example.test/other", key=KEY, anchor_file=journal
    )
    other_id = other.get(*IDENTITY)["id"]
    assert other_id != first_id
    with pytest.raises(Denied) as refused:
        other.open_anchors()
    assert refused.value.code == "integrity_failed"


def test_production_still_refuses_to_start_without_its_services():
    with pytest.raises(hosted.HostedConfigError) as refused:
        hosted.load_config({"STUDIO_PROFILE": "production"})
    assert refused.value.code in ("invalid_profile_setting", "production_dependencies_unavailable")
