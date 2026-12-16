"""The storage contract on the SQLite store. Runs in the guarded suite; no server needed."""

import pytest
from workflow_studio_server.store import SQLiteStore
from workflow_studio_server.store.testing import connection

from storage_tests.contract import *  # noqa: F403
from storage_tests.contract import KEY, Ring


@pytest.fixture
def store(tmp_path):
    opened = SQLiteStore(tmp_path / "store.sqlite", key=KEY)
    holder = {"store": opened}
    opened._holder = holder
    yield opened
    holder["store"].close()


@pytest.fixture
def tamper(store):
    def tamper(kind, key, team, text):
        connection(store).execute(
            "UPDATE documents SET body=? WHERE kind=? AND id=? AND team=?", (text, kind, key, team)
        )

    return tamper


@pytest.fixture
def reopen(store, tmp_path):
    def reopen(shapes=None):
        store._holder["store"].close()
        again = SQLiteStore(tmp_path / "store.sqlite", key=KEY, shapes=shapes)
        store._holder["store"] = again
        return again

    return reopen


@pytest.fixture
def raw(store):
    def raw(kind, key, team):
        row = (
            connection(store._holder["store"])
            .execute(
                "SELECT body FROM documents WHERE kind=? AND id=? AND team=?", (kind, key, team)
            )
            .fetchone()
        )
        return row[0]

    return raw


@pytest.fixture
def resign(store):
    from workflow_studio_server.contracts import encoded

    def resign(kind, key, team, stored):
        current = store._holder["store"]
        connection(current).execute(
            "INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?)",
            (kind, key, team, encoded(stored), current._sign(kind, key, team, stored)),
        )

    return resign


def test_a_key_ring_binds_the_audit_sequence(tmp_path):
    store = SQLiteStore(tmp_path / "ring.sqlite", key=Ring("k1", KEY))
    try:
        with store.write() as tx:
            tx.put("principal", "p", "lab", {"enabled": True}, sequence=7)
        assert store.signed("principal", "p", "lab") == ({"enabled": True}, "k1", 7)
    finally:
        store.close()
