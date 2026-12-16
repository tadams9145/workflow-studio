"""Private in-memory store with the document and transaction semantics of Studio."""

import hmac
import json
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from secrets import token_bytes
from threading import RLock
from typing import Any, Literal, overload
from uuid import uuid4

from .. import checkpoint_lifecycle
from ..contracts import Denied, encoded
from ..interfaces.storage import (
    BODY_REFUSED,
    DOCUMENT_EXISTS,
    INTEGRITY_FAILED,
    NOT_WRITER,
    PAGE_SIZE,
    PENDING_RUN_STATUSES,
    UNAVAILABLE,
    Claim,
    Page,
)
from ..row_auth import row_mac
from .due import sqlite_schedule
from .journal import SQLITE_INDEXES, JournalQueries
from .list_queries import SQLITE_RELEASE_INDEX


def _check_text(value: Any) -> None:
    if isinstance(value, str):
        if "\0" in value:
            raise ValueError()
        value.encode("utf-8")
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_text(key)
            _check_text(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _check_text(item)


class MemoryStore(JournalQueries):
    """A signed store whose lifetime is limited to its private SQLite connection."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._closed = False
        # Runs once after the outermost write commits (interfaces/storage.py, Store).
        self.after_commit: Callable[[], None] | None = None
        self._key = token_bytes(32)
        self._namespace = uuid4().hex
        self.connection = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            # The table shape is also consumed by the existing SQLite runtime until 7B1
            # replaces its direct SQL with calls through the store interface.
            self.connection.executescript("""
                CREATE TABLE documents (
                    kind TEXT, id TEXT, team TEXT, body TEXT, digest TEXT,
                    PRIMARY KEY(kind,id,team)
                );
                CREATE TABLE document_sequence (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, id TEXT, team TEXT,
                    UNIQUE(kind,id,team)
                );
                CREATE TRIGGER add_sequence AFTER INSERT ON documents BEGIN
                    INSERT INTO document_sequence(kind,id,team) VALUES(NEW.kind,NEW.id,NEW.team);
                END;
                CREATE TRIGGER remove_sequence AFTER DELETE ON documents BEGIN
                    DELETE FROM document_sequence
                    WHERE kind=OLD.kind AND id=OLD.id AND team=OLD.team;
                END;
                """)
            for index in (*SQLITE_INDEXES, SQLITE_RELEASE_INDEX):
                self.connection.execute(index)
            self.connection.execute(
                "CREATE INDEX sequence_listing ON document_sequence(kind,team,seq)"
            )
            self.schedule = sqlite_schedule(self.connection)
            with self.write() as transaction:
                transaction.insert("store_identity", "root", "_store", {"id": self._namespace})
        except BaseException:
            self.close()
            raise

    def key(self) -> bytes:
        """The private signing key, which the runtime reads once to sign cursors."""
        return self._key

    @property
    def lock(self) -> RLock:
        return self._lock

    @property
    def in_transaction(self) -> bool:
        return self.connection.in_transaction

    @property
    def lease(self) -> "MemoryStore":
        return self

    @property
    def held(self) -> bool:
        return not self._closed

    def retry_after_seconds(self) -> int:
        return 1

    def schema_number(self) -> int:
        return 1

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self.connection.close()
                self._closed = True

    def _mac(self, kind: str, key: str, team: str, body: Mapping[str, Any]) -> str:
        namespace = (
            "" if (kind, key, team) == ("store_identity", "root", "_store") else self._namespace
        )
        return row_mac(self._key, kind, key, team, body, namespace)

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[True] = True
    ) -> dict[str, Any]: ...

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[False]
    ) -> dict[str, Any] | None: ...

    def get(self, kind: str, key: str, team: str, required: bool = True) -> dict[str, Any] | None:
        with self._lock:
            row = self.connection.execute(
                "SELECT body,digest FROM documents WHERE kind=? AND id=? AND team=?",
                (kind, key, team),
            ).fetchone()
            if row is None:
                if not required:
                    return None
                raise Denied(UNAVAILABLE, "This item is not available in your workspace.", 404)
            return self._verified(kind, key, team, row[0], row[1])

    def _journal_rows(self, sql: str, **params: Any) -> Sequence[Sequence[Any]]:
        with self._lock:
            return self.connection.execute(sql, params).fetchall()

    def _verified(self, kind: str, key: str, team: str, text: str, check: str) -> dict[str, Any]:
        try:
            body = json.loads(text)
            if isinstance(body, dict) and hmac.compare_digest(
                check, self._mac(kind, key, team, body)
            ):
                return body
        except (TypeError, ValueError, RecursionError):
            pass
        raise Denied(INTEGRITY_FAILED, "The stored document failed verification.", 409)

    def list_page(
        self,
        kind: str,
        team: str,
        *,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> Page:
        if not 1 <= limit <= PAGE_SIZE:
            raise ValueError(f"Choose a page size from 1 to {PAGE_SIZE}.")
        if cursor is not None and (
            not cursor.isascii() or not cursor.isdigit() or len(cursor) > 19
        ):
            raise Denied("invalid_cursor", "Use the cursor from the previous page.", 422)
        boundary = int(cursor) if cursor is not None else None
        if boundary is not None and not 0 < boundary <= 2**63 - 1:
            raise Denied("invalid_cursor", "Use the cursor from the previous page.", 422)
        with self._lock:
            rows = self.connection.execute(
                "SELECT seq,s.id FROM document_sequence s JOIN documents d USING(kind,id,team) "
                "WHERE s.kind=? AND s.team=? AND seq <= ? "
                "AND (? IS NULL OR json_extract(d.body, '$.status') = ?) "
                "ORDER BY seq DESC LIMIT ?",
                (kind, team, boundary - 1 if boundary else 2**63 - 1, status, status, limit + 1),
            ).fetchall()
        next_cursor = str(rows[limit - 1][0]) if len(rows) > limit else None
        return Page(tuple(key for _, key in rows[:limit]), next_cursor)

    @contextmanager
    def write(self) -> Iterator["MemoryStore"]:
        """One write transaction. Called inside an open one it joins it, and the outermost
        opener ends it: it commits on a normal exit and rolls back on any exception."""
        with self._lock:
            if not self.held:
                raise Denied(NOT_WRITER, "The store is closed.", 503)
            if self.connection.in_transaction:
                yield self
                return
            self.schedule.begin()
            try:
                with self.connection:
                    self.connection.execute("BEGIN IMMEDIATE")
                    yield self
            except BaseException:
                self.schedule.rolled_back()
                raise
            self.schedule.committed()
            if self.after_commit is not None:
                self.after_commit()

    def _write(self, kind: str, key: str, team: str, body: Mapping[str, Any], update: str) -> None:
        document = dict(body)
        try:
            # Reject the same characters PostgreSQL cannot store in a structured body.
            _check_text(document)
            data = encoded(document)
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise Denied(BODY_REFUSED, "This document cannot be stored.", 422) from None
        try:
            self.connection.execute(
                "INSERT INTO documents VALUES(?,?,?,?,?) " + update,
                (kind, key, team, data, self._mac(kind, key, team, document)),
            )
            self.schedule.written(kind, key, team, document)
        except sqlite3.IntegrityError:
            raise Denied(DOCUMENT_EXISTS, "This document already exists.", 409) from None

    # ``sequence`` is the audit record a row is bound to. A private store keeps no audit
    # chain, so it binds nothing and takes the argument only to keep the contract's shape.
    def insert(
        self, kind: str, key: str, team: str, body: Mapping[str, Any], *, sequence: int = 0
    ) -> None:
        self._write(kind, key, team, body, "")

    def put(
        self, kind: str, key: str, team: str, body: Mapping[str, Any], *, sequence: int = 0
    ) -> None:
        self._write(
            kind,
            key,
            team,
            body,
            "ON CONFLICT(kind,id,team) DO UPDATE SET body=excluded.body,digest=excluded.digest",
        )

        if kind == "run":
            checkpoint_lifecycle.mark(self, team, key, body)

    def delete(self, kind: str, key: str, team: str) -> None:
        self.connection.execute(
            "DELETE FROM documents WHERE kind=? AND id=? AND team=?", (kind, key, team)
        )
        self.schedule.deleted(kind, key, team)

    @staticmethod
    def _checkpoint_key(run_id: str, checkpoint_id: str) -> str:
        return f"{run_id}.{checkpoint_id}"

    def put_checkpoint(
        self, team: str, run_id: str, checkpoint_id: str, body: Mapping[str, Any]
    ) -> None:
        with self.write() as transaction:
            transaction.put("checkpoint", self._checkpoint_key(run_id, checkpoint_id), team, body)

    def get_checkpoint(self, team: str, run_id: str, checkpoint_id: str) -> dict[str, Any] | None:
        return self.get("checkpoint", self._checkpoint_key(run_id, checkpoint_id), team, False)

    def checkpoint_ids(self, team: str, run_id: str) -> tuple[str, ...]:
        prefix = run_id + "."
        with self._lock:
            rows = self.connection.execute(
                "SELECT id FROM document_sequence WHERE kind='checkpoint' AND team=? "
                "AND substr(id,1,?)=? ORDER BY seq",
                (team, len(prefix), prefix),
            ).fetchall()
        return tuple(key[len(prefix) :] for (key,) in rows)

    def delete_checkpoints(self, team: str, run_id: str) -> None:
        with self.write() as transaction:
            for checkpoint in self.checkpoint_ids(team, run_id):
                transaction.delete("checkpoint", self._checkpoint_key(run_id, checkpoint), team)
            checkpoint_lifecycle.delete_head(transaction, team, run_id)

    def keys(
        self, kind: str, team: str, limit: int = 100, *, prefix: str | None = None
    ) -> list[str]:
        """Keys newest first, unverified; ``limit=-1`` is all."""
        query = "SELECT id FROM document_sequence WHERE kind=? AND team=?"
        params: list[Any] = [kind, team]
        if prefix is not None:
            query += " AND substr(id, 1, ?) = ?"
            params += [len(prefix), prefix]
        with self._lock:
            rows = self.connection.execute(query + " ORDER BY seq DESC LIMIT ?", (*params, limit))
            return [row[0] for row in rows.fetchall()]

    def queued_everywhere(
        self, statuses: Sequence[str] = PENDING_RUN_STATUSES
    ) -> Iterator[tuple[str, str]]:
        """(run ID, team) across every workspace, oldest first."""
        with self._lock:
            pairs = [
                (key, owner)
                for key, (owner, run) in self._queue_rows(None)
                if run.get("status") in statuses
            ]
        return iter(pairs)

    def queued(self, team: str, statuses: Sequence[str]) -> Iterator[str]:
        # Signed status is read from each returned document before the caller acts on it.
        with self._lock:
            keys = [
                key for key, (_, run) in self._queue_rows(team) if run.get("status") in statuses
            ]
        return iter(keys)

    def _queue_rows(self, team: str | None) -> Iterator[tuple[str, tuple[str, dict[str, Any]]]]:
        for key, owner in self.connection.execute(
            "SELECT id,team FROM document_sequence WHERE kind='run' "
            "AND (? IS NULL OR team=?) ORDER BY seq",
            (team, team),
        ):
            yield key, (owner, self.get("run", key, owner))

    def claim_next(self, worker: str, now: str) -> Claim | None:
        """The oldest unclaimed claimable run whose not-before time has passed. The body is
        returned as stored; the claim
        holds until the run is next written, as on the SQLite and PostgreSQL stores."""
        with self.write():
            rows = self.schedule.claim(worker, now)
        if not rows:
            return None
        key, team = rows[0]
        return Claim(key, team, self.get("run", key, team))
