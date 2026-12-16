"""The SQLite store. One file, one connection, the file lock as the lease."""

import fcntl
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, overload
from uuid import uuid4

from .. import checkpoint_lifecycle
from ..contracts import Denied, encoded
from .audit import AnchorConflict, AnchorStream
from .binding import bound_sequence
from .bodies import refuse_unstorable
from .due import sqlite_schedule
from .interface import (
    DOCUMENT_EXISTS,
    INTEGRITY_FAILED,
    PAGE_SIZE,
    PENDING_RUN_STATUSES,
    UNAVAILABLE,
    Claim,
    FirstShapes,
    Page,
    Shapes,
    Signer,
)
from .journal import SQLITE_INDEXES, JournalQueries
from .list_queries import SQLITE_LIST_SCHEMA
from .shaping import for_reading, for_writing, stored_shape
from .signing import as_signer
from .sqlite_anchors import LocalAnchors, anchor_path

SCHEMA_NUMBER = 1
IDENTITY = ("store_identity", "root", "_store")
_CHECKPOINT = "checkpoint"

# Errors the driver raises. Callers that report an unavailable store catch this.
StoreError = sqlite3.Error


def transient_write_error(error: StoreError) -> bool:
    """Only temporary operational failures may enter bounded receipt recovery."""
    if not isinstance(error, sqlite3.OperationalError):
        return False
    code = getattr(error, "sqlite_errorcode", None)
    # Python-raised operational errors carry no SQLite result code. For native
    # errors compare the primary result code, including extended busy/lock codes.
    return code is None or (code & 0xFF) in {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_INTERRUPT,
        sqlite3.SQLITE_IOERR,
    }


class StoreInUse(RuntimeError):
    """Another process holds this store's lease."""


@dataclass(frozen=True)
class FileLease:
    """On SQLite the file lock is the lease, and it is held while the store is open."""

    store: "SQLiteStore"

    @property
    def held(self) -> bool:
        return not self.store.closed

    def retry_after_seconds(self) -> int:
        return 1


def _status_filter(statuses: Sequence[str]) -> tuple[str, list[str]]:
    # JSON status is only a scheduling hint. Callers verify the whole row before use.
    # Count unreadable JSON as matching because its status is unknown.
    marks = ",".join("?" * len(statuses))
    return (
        f" AND CASE WHEN json_valid(body) THEN json_extract(body, '$.status') IN ({marks}) ELSE 1 END",
        list(statuses),
    )


class SQLiteStore(JournalQueries):
    def __init__(self, path: Path, *, key: "bytes | Signer", shapes: "Shapes | None" = None):
        self._signer = as_signer(key)
        # Each kind's current and readable shape. Every kind is at shape 1 until a release
        # registers another.
        self.shapes: Shapes = shapes if shapes is not None else FirstShapes()
        # Called after the outermost transaction commits; never after a rollback.
        self.after_commit: Callable[[], None] | None = None
        self._store_id = ""
        # Serialises the one connection. The runtime uses it as its process lock too.
        self.lock = threading.RLock()
        self.closed = False
        self._lease = FileLease(self)
        # Recovery must never classify a different runtime's active run as interrupted.
        path = path.resolve()
        self.path = path
        if path.exists() and path.stat().st_nlink > 1:
            raise StoreInUse("Use a Studio database without hard links.")
        # Use a sidecar because locking the database itself conflicts with SQLite on macOS.
        self._lock_file = path.with_name(f"{path.name}.lock").open("ab")
        try:
            try:
                fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StoreInUse("This Studio database is already open.") from None
            # Autocommit mode: this class opens and ends every transaction itself.
            self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            try:
                self._db.execute("PRAGMA synchronous=FULL")
                self._initialize()
            except BaseException:
                self._db.close()
                raise
        except BaseException:
            self._lock_file.close()
            raise

    def _initialize(self) -> None:
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS documents (kind TEXT, id TEXT, team TEXT, body TEXT, digest TEXT, PRIMARY KEY(kind,id,team))"
        )
        self.schedule = sqlite_schedule(self._db)
        identity = self.get(*IDENTITY, required=False)
        if identity is None:
            if self._db.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
                raise Denied(INTEGRITY_FAILED, "The store requires a reviewed migration.", 409)
            identity = {"id": uuid4().hex}
            with self.write() as tx:
                tx.put(*IDENTITY, identity)
        self._store_id = identity["id"]
        for index in (*SQLITE_INDEXES, *SQLITE_LIST_SCHEMA):
            self._db.execute(index)

    def _journal_rows(self, sql: str, **params: Any) -> Sequence[Sequence[Any]]:
        with self.lock:
            return self._db.execute(sql, params).fetchall()

    # Signing --------------------------------------------------------------------------

    def _namespace(self, kind: str, key: str, team: str) -> str:
        return "" if (kind, key, team) == IDENTITY else self._store_id

    def _sign(self, kind: str, key: str, team: str, body: Any, sequence: int = 0) -> str:
        return self._signer.sign(kind, key, team, body, self._namespace(kind, key, team), sequence)

    # Documents ------------------------------------------------------------------------

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[True] = True
    ) -> dict[str, Any]: ...

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[False]
    ) -> dict[str, Any] | None: ...

    def get(self, kind: str, key: str, team: str, required: bool = True) -> dict[str, Any] | None:
        found = self.signed(kind, key, team)
        if found is None:
            if required:
                raise Denied(UNAVAILABLE, "This item is not available in your workspace.", 404)
            return None
        return found[0]

    def signed(self, kind: str, key: str, team: str) -> tuple[dict[str, Any], str, int] | None:
        """The verified product body at its kind's current shape, with the name of the key
        that signed it and the audit sequence bound into its check, or None when absent."""
        found = self._stored(kind, key, team)
        if found is None:
            return None
        stored, name, sequence = found
        identity = (kind, key, team) == IDENTITY
        return for_reading(self.shapes, kind, stored, identity=identity), name, sequence

    def shape(self, kind: str, key: str, team: str) -> int | None:
        """The verified stored shape of a document, or None when absent."""
        found = self._stored(kind, key, team)
        return None if found is None else stored_shape(found[0])

    def _stored(self, kind: str, key: str, team: str) -> tuple[dict[str, Any], str, int] | None:
        """The stored body after its check verifies; the shape is read only after that."""
        with self.lock:
            row = self._db.execute(
                "SELECT body,digest FROM documents WHERE kind=? AND id=? AND team=?",
                (kind, key, team),
            ).fetchone()
        if row is None:
            return None
        return self._checked_row(kind, key, team, row[0], row[1])

    def _verified(self, kind: str, key: str, team: str, text: str, check: str) -> dict[str, Any]:
        stored, _, _ = self._checked_row(kind, key, team, text, check)
        return for_reading(self.shapes, kind, stored, identity=False)

    def _checked_row(
        self, kind: str, key: str, team: str, text: str, check: str
    ) -> tuple[dict[str, Any], str, int]:
        try:
            body = json.loads(text)
            if isinstance(body, dict):
                name, sequence = self._signer.verify(
                    kind, key, team, body, self._namespace(kind, key, team), check
                )
                return body, name, sequence
        except (ValueError, TypeError, RecursionError):
            pass
        raise Denied(
            INTEGRITY_FAILED,
            "Stored evidence could not be verified. Start a fresh run after investigation.",
            409,
        )

    def list_page(
        self,
        kind: str,
        team: str,
        *,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> Page:
        if limit < 1:
            raise ValueError("A page holds at least one item.")
        query = "SELECT rowid, id FROM documents WHERE kind=? AND team=?"
        params: list[Any] = [kind, team]
        if cursor is not None:
            query += " AND rowid < ?"
            params.append(int(cursor))
        if status is not None:
            clause, values = _status_filter([status])
            query += clause
            params += values
        with self.lock:
            rows = self._db.execute(
                query + " ORDER BY rowid DESC LIMIT ?", (*params, limit + 1)
            ).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(tuple(key for _, key in rows), str(rows[-1][0]) if more else None)

    def keys(
        self, kind: str, team: str, limit: int = 100, *, prefix: str | None = None
    ) -> list[str]:
        """Keys newest first without reading or verifying bodies. ``limit=-1`` is all.

        The runtime's unpaged listing as built. Lane 7B2 replaces its callers with
        ``list_page``.
        """
        query = "SELECT id FROM documents WHERE kind=? AND team=?"
        params: list[Any] = [kind, team]
        if prefix is not None:
            query += " AND substr(id, 1, ?) = ?"
            params += [len(prefix), prefix]
        with self.lock:
            rows = self._db.execute(
                query + " ORDER BY rowid DESC LIMIT ?", (*params, limit)
            ).fetchall()
        return [row[0] for row in rows]

    # Writes ---------------------------------------------------------------------------

    @contextmanager
    def write(self) -> Iterator["_Transaction"]:
        """A write transaction. Opening one while one is open joins it; whoever opened
        it ends it."""
        delivery: Callable[[], None] | None = None
        with self.lock:
            if self._db.in_transaction:
                yield _Transaction(self)
                return
            # IMMEDIATE keeps checked facts and their writes in one SQLite transaction.
            self._db.execute("BEGIN IMMEDIATE")
            self.schedule.begin()
            try:
                yield _Transaction(self)
            except BaseException:
                self.schedule.rolled_back()
                if self._db.in_transaction:
                    self._db.rollback()
                raise
            else:
                if self._db.in_transaction:
                    try:
                        self._db.commit()
                    except BaseException:
                        self._db.rollback()
                        self.schedule.rolled_back()
                        raise
                self.schedule.committed()
                delivery = self.after_commit
        # After the lock is released, so the audit notification never holds the store.
        if delivery is not None:
            delivery()

    @property
    def in_transaction(self) -> bool:
        return self._db.in_transaction

    def open_anchors(self) -> AnchorStream:
        """The local, restore-independent anchor journal beside this database (lane 7E)."""
        anchors = LocalAnchors(anchor_path(self.path))
        try:
            anchors.bind(self._store_id)
        except AnchorConflict:
            anchors.close()
            raise Denied(
                INTEGRITY_FAILED, "The database does not match its audit anchors.", 409
            ) from None
        except BaseException:
            anchors.close()
            raise
        return anchors

    def rows(self, kind: str | None = None) -> Iterator[tuple[str, str, str, str]]:
        """(kind, ID, team, check) of every row, oldest first, without verifying bodies.
        For whole-store audits and re-signing."""
        query, params = "SELECT kind, id, team, digest FROM documents", []
        if kind is not None:
            query += " WHERE kind=?"
            params.append(kind)
        with self.lock:
            rows = self._db.execute(query + " ORDER BY rowid", params).fetchall()
        yield from rows

    def _write(
        self, kind: str, key: str, team: str, body: Any, *, replace: bool, sequence: int = 0
    ) -> None:
        # The one signed write path (06-SPECS section 2.1 item 3).
        sequence = bound_sequence(self.signed, kind, key, team, body, sequence, replace=replace)
        stored, _shape = for_writing(
            self.shapes, kind, body, identity=(kind, key, team) == IDENTITY
        )
        refuse_unstorable(stored)
        statement = "INSERT INTO documents VALUES(?,?,?,?,?)"
        if replace:
            statement += (
                " ON CONFLICT(kind,id,team) DO UPDATE SET body=excluded.body,digest=excluded.digest"
            )
        values = (kind, key, team, encoded(stored), self._sign(kind, key, team, stored, sequence))
        try:
            self._db.execute(statement, values)
            self.schedule.written(kind, key, team, body)
        except sqlite3.IntegrityError as error:
            # Only the key's uniqueness is a refusal; any other failure stays a fault.
            if replace or error.sqlite_errorname != "SQLITE_CONSTRAINT_PRIMARYKEY":
                raise
            raise Denied(DOCUMENT_EXISTS, "This record already exists.", 409) from None

    # Checkpoints ----------------------------------------------------------------------

    @staticmethod
    def _checkpoint_key(run_id: str, checkpoint_id: str) -> str:
        return f"{run_id}.{checkpoint_id}"

    def put_checkpoint(
        self, team: str, run_id: str, checkpoint_id: str, body: Mapping[str, Any]
    ) -> None:
        with self.write() as tx:
            tx.put(_CHECKPOINT, self._checkpoint_key(run_id, checkpoint_id), team, body)

    def get_checkpoint(self, team: str, run_id: str, checkpoint_id: str) -> dict[str, Any] | None:
        return self.get(
            _CHECKPOINT, self._checkpoint_key(run_id, checkpoint_id), team, required=False
        )

    def checkpoint_ids(self, team: str, run_id: str) -> Sequence[str]:
        prefix = self._checkpoint_key(run_id, "")
        with self.lock:
            rows = self._db.execute(
                "SELECT id FROM documents WHERE kind=? AND team=? AND substr(id, 1, ?) = ? ORDER BY rowid",
                (_CHECKPOINT, team, len(prefix), prefix),
            ).fetchall()
        return [key[len(prefix) :] for (key,) in rows]

    def delete_checkpoints(self, team: str, run_id: str) -> None:
        prefix = self._checkpoint_key(run_id, "")
        with self.write() as tx:
            self._db.execute(
                "DELETE FROM documents WHERE kind=? AND team=? AND substr(id, 1, ?) = ?",
                (_CHECKPOINT, team, len(prefix), prefix),
            )
            checkpoint_lifecycle.delete_head(tx, team, run_id)

    # The run queue --------------------------------------------------------------------

    def queued(self, team: str, statuses: Sequence[str]) -> Iterator[str]:
        for run_id, _ in self._queue(statuses, team):
            yield run_id

    def queued_everywhere(
        self, statuses: Sequence[str] = PENDING_RUN_STATUSES
    ) -> Iterator[tuple[str, str]]:
        """(run ID, team) across every workspace, oldest first. Recovery and the worker
        serve every workspace in one process. Change request to the architect: the
        interface's ``queued`` takes one team."""
        yield from self._queue(statuses, None)

    def _queue(self, statuses: Sequence[str], team: str | None) -> list[tuple[str, str]]:
        status = "(CASE WHEN json_valid(body) THEN json_extract(body,'$.status') END)"
        params = list(statuses)
        marks = ",".join("?" * len(statuses))
        query = (
            "SELECT id, team FROM documents INDEXED BY generic_status WHERE kind='run' "
            f"AND ({status} IN ({marks}) OR {status} IS NULL)"
        )
        if team is not None:
            query += " AND team=?"
            params.append(team)
        with self.lock:
            rows = self._db.execute(query + " ORDER BY rowid", params).fetchall()
        return [(run_id, owner) for run_id, owner in rows]

    def claim_next(self, worker: str, now: str) -> Claim | None:
        """The oldest unclaimed claimable run whose not-before time has passed, marked as
        claimed until it is next written.
        A row that fails its check is claimed and refused, so it is not offered again. A
        claim made in a transaction that rolls back is handed back."""
        with self.write():
            rows = self.schedule.claim(worker, now)
        if not rows:
            return None
        # Verified after the claim is recorded, so a damaged row stays claimed.
        run_id, team = rows[0]
        return Claim(run_id, team, self.get("run", run_id, team))

    # The lease and schema -------------------------------------------------------------

    @property
    def lease(self) -> FileLease:
        return self._lease

    def schema_number(self) -> int:
        return SCHEMA_NUMBER

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
            try:
                self._db.close()
            finally:
                self._lock_file.close()


class _Transaction:
    """The write side of an open transaction. Reads see its own writes."""

    def __init__(self, store: SQLiteStore):
        self._store = store

    def get(self, kind: str, key: str, team: str, required: bool = True) -> dict[str, Any] | None:
        return self._store.get(kind, key, team, required)  # type: ignore[call-overload,no-any-return]

    def list_page(
        self,
        kind: str,
        team: str,
        *,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> Page:
        return self._store.list_page(kind, team, status=status, cursor=cursor, limit=limit)

    def put(
        self, kind: str, key: str, team: str, body: Mapping[str, Any], *, sequence: int = 0
    ) -> None:
        self._store._write(kind, key, team, body, replace=True, sequence=sequence)
        if kind == "run":
            checkpoint_lifecycle.mark(self, team, key, body)

    def insert(
        self, kind: str, key: str, team: str, body: Mapping[str, Any], *, sequence: int = 0
    ) -> None:
        self._store._write(kind, key, team, body, replace=False, sequence=sequence)

    def delete(self, kind: str, key: str, team: str) -> None:
        self._store._db.execute(
            "DELETE FROM documents WHERE kind=? AND id=? AND team=?", (kind, key, team)
        )
        self._store.schedule.deleted(kind, key, team)
