"""Test helper on the store interface. Tests that tamper with or inspect stored rows
use this instead of opening the database themselves. Never imported by the product."""

import sqlite3
from collections.abc import Sequence
from typing import Any

from .sqlite import SQLiteStore


def connection(target: Any) -> Any:
    """The raw connection of a store, or of the store a ``Studio`` was handed.

    For SQLite this is the store's own connection, in autocommit mode: each statement
    outside ``store.write()`` commits by itself. For PostgreSQL it is a small adapter on the
    store's one connection that takes the same ``?`` placeholders, so a test that reads or
    tampers with rows runs unchanged on either store.
    """
    store = getattr(target, "store", target)
    if isinstance(store, SQLiteStore):
        return store._db
    from .postgres import PostgresStore

    if isinstance(store, PostgresStore):
        return _PostgresRows(store)
    raise TypeError("Raw SQL access exists only for the SQLite and PostgreSQL stores.")


class _PostgresRows:
    def __init__(self, store: Any) -> None:
        self._store = store
        self._rows: list[list[Any]] = []

    def execute(self, statement: str, parameters: Sequence[Any] = ()) -> "_PostgresRows":
        parts = statement.split("?")
        if len(parts) - 1 != len(parameters):
            raise ValueError("One parameter for each placeholder.")
        named = "".join(f"{part}:p{i}" for i, part in enumerate(parts[:-1])) + parts[-1]
        with self._store.lock:
            self._rows = (
                self._store._db.run(named, **{f"p{i}": value for i, value in enumerate(parameters)})
                or []
            )
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return tuple(self._rows[0]) if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in self._rows]


class LegacyHandle:
    """What tests written before the store call ``studio.db``, with production semantics.

    ``with studio.db:`` opens the store's own write transaction (BEGIN IMMEDIATE, joined if
    one is open, rolled back on any exception), as the server's writes do. Everything else,
    such as ``execute``, ``total_changes`` and ``in_transaction``, is the store's one
    connection, so a test that counts changes or tampers with a row sees exactly what the
    server does.
    """

    def __init__(self, store: SQLiteStore):
        self._store = store
        self._open: list[Any] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store._db, name)

    def __enter__(self) -> sqlite3.Connection:
        block = self._store.write()
        block.__enter__()
        self._open.append(block)
        return self._store._db

    def __exit__(self, *raised: Any) -> bool | None:
        ended: bool | None = self._open.pop().__exit__(*raised)
        return ended


def legacy_handle(target: Any) -> LegacyHandle:
    if not isinstance(getattr(target, "store", target), SQLiteStore):
        raise TypeError("The legacy studio.db handle exists only for the SQLite store.")
    return LegacyHandle(getattr(target, "store", target))
