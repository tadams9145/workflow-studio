"""Bounded key seeks on the existing (kind, id, team) document primary key.

The UTC time is the fixed-width first part of a due ticket's id. No queue changes
to the schema or historical bodies are needed. These keys are only hints. The
writer verifies both signed documents in the transaction that moves the ticket.
"""

from typing import Any

from .memory import MemoryStore
from .postgres import PostgresStore
from .sqlite import SQLiteStore


def seek(
    store: Any,
    kind: str,
    *,
    limit: int,
    before: str | None = None,
    after: tuple[str, str] | None = None,
    team: str | None = None,
) -> list[tuple[str, str]]:
    """Read at most one page of (key, team) pairs. Never materialize bodies."""
    if not 1 <= limit <= 100:
        raise ValueError("A work page must contain 1 to 100 keys.")
    query = "SELECT id, team FROM documents WHERE kind = :kind"
    params: dict[str, Any] = {"kind": kind, "n": limit}
    if before is not None:
        query += " AND id < :end_id"
        params["end_id"] = before
    if after is not None:
        query += " AND (id, team) > (:last_id, :last_team)"
        params.update(last_id=after[0], last_team=after[1])
    if team is not None:
        query += " AND team = :team"
        params["team"] = team
    query += " ORDER BY id, team LIMIT :n"
    with store.lock:
        if isinstance(store, PostgresStore):
            return [(row[0], row[1]) for row in store._run(query, **params)]
        if isinstance(store, SQLiteStore):
            return list(store._db.execute(query, params))
        if isinstance(store, MemoryStore):
            return list(store.connection.execute(query, params))
        raise TypeError("The store does not support pricing job seeks.")
