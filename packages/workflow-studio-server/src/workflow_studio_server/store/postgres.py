"""The PostgreSQL store (06-SPECS section 2.2, lane 7B2).

One writer at a time (AR-23): the writer holds a session-level advisory lock on one
connection, made directly to the server, and runs every write transaction on that same
connection. A process without the lock is a standby: it reads, and every write is refused
with ``not_writer`` and a retry time. If the writer's connection is lost, the server has
released the lock and rolled back what was open; the store reports the loss and the
process stops.

Bodies are kept as the exact text the check was computed over, with a structured copy
beside it (``data``). Status, last-changed time and a run's not-before time are columns
derived from the body in the same write (AR-29). Every document has a sequence number
assigned on insert; anything ordered uses it.

The driver is pg8000 (BSD-3-Clause), pure Python.
"""

import json
import ssl
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, overload
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from .. import checkpoint_lifecycle
from ..contracts import Denied, encoded
from .audit import AnchorConflict, AnchorStream
from .binding import bound_sequence
from .bodies import refuse_unstorable
from .due import Schedule
from .interface import (
    DOCUMENT_EXISTS,
    INTEGRITY_FAILED,
    NOT_WRITER,
    PAGE_SIZE,
    PENDING_RUN_STATUSES,
    UNAVAILABLE,
    Claim,
    FirstShapes,
    Page,
    Shapes,
    Signer,
)
from .journal import JournalQueries
from .shaping import for_reading, for_writing, stored_shape
from .signing import as_signer
from .sqlite import IDENTITY
from .sqlite_anchors import LocalAnchors

SCHEMA_NUMBER = 6

# The advisory lock keys. They identify the Studio's lease and the migration job.
LEASE_KEY = 0x57_53_31_00  # "WS1\0"
MIGRATION_KEY = 0x57_53_31_01
_CHECKPOINT = "checkpoint"
_UNIQUE_VIOLATION = "23505"


class StoreUnavailable(RuntimeError):
    """The database cannot be reached, or its schema does not support this build."""


class LeaseLost(RuntimeError):
    """The writer's connection was lost. The process must stop writing and exit."""


@dataclass(frozen=True)
class Target:
    user: str
    host: str
    port: int
    database: str


def parse_url(url: str) -> Target:
    """``postgresql://[<user>@]<host>[:port]/<database>``. A password is refused, always.
    Without a user the service role ``studio`` is used; in production the managed identity
    signs in as that role."""
    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgres"):
        raise ValueError("STUDIO_DATABASE_URL must start with postgresql://")
    if parts.password is not None:
        raise ValueError("STUDIO_DATABASE_URL must not carry a password.")
    database = unquote(parts.path.lstrip("/"))
    if not parts.hostname or not database or "/" in database:
        raise ValueError("STUDIO_DATABASE_URL needs a host and a database.")
    user = unquote(parts.username) if parts.username else "studio"
    return Target(user, parts.hostname, parts.port or 5432, database)


def connect(
    target: Target, password: Callable[[], str] | None = None, *, application: str = "studio"
) -> Any:
    try:
        import pg8000.native  # type: ignore[import-untyped,import-not-found,unused-ignore]
    except ImportError:
        raise StoreUnavailable(
            "The PostgreSQL driver is not installed (the project's postgres extra)."
        ) from None

    connection = pg8000.native.Connection(
        target.user,
        host=target.host,
        port=target.port,
        database=target.database,
        password=password() if password else None,
        ssl_context=(
            ssl.create_default_context()
            if password is not None and target.host not in {"localhost", "127.0.0.1", "::1"}
            else None
        ),
        application_name=application,
        tcp_keepalive=True,
        timeout=30,
    )
    # A dead peer is noticed within a minute, and an idle transaction cannot hold rows.
    connection.run("SET idle_in_transaction_session_timeout = '60s'")
    connection.run("SET tcp_keepalives_idle = 20")
    connection.run("SET tcp_keepalives_interval = 10")
    connection.run("SET tcp_keepalives_count = 3")
    return connection


def _code(error: BaseException) -> str | None:
    detail = error.args[0] if error.args else None
    return detail.get("C") if isinstance(detail, dict) else None


def _connection_lost(error: BaseException) -> bool:
    import pg8000.exceptions  # type: ignore[import-untyped,import-not-found,unused-ignore]

    return isinstance(error, (pg8000.exceptions.InterfaceError, OSError))


def _derived(body: Mapping[str, Any]) -> tuple[str | None, str | None, str | None]:
    """Status and not-before time from the body. The third column, the child run a run
    waited on, stays in schema 1 and is always empty: no workflow embeds another (BU-06)."""
    status = body.get("status")
    not_before = body.get("not_before")
    return (
        status if isinstance(status, str) else None,
        not_before if isinstance(not_before, str) else None,
        None,
    )


@dataclass
class DatabaseLease:
    store: "PostgresStore"

    @property
    def held(self) -> bool:
        return self.store._writer and not self.store.closed

    def retry_after_seconds(self) -> int:
        return 1


class PostgresStore(JournalQueries):
    _journal_id = 'id COLLATE "C"'
    _canonical = "length(id)=23 AND translate(substr(id,5),'0123456789','')=''"
    _related_run = (
        "CASE WHEN kind='request' THEN CAST(body AS jsonb)->>'run_id' "
        "ELSE CAST(body AS jsonb)->'binding'->>'run_id' END"
    )

    def _journal_rows(self, sql: str, **params: Any) -> Sequence[Sequence[Any]]:
        with self.lock:
            return self._run(sql, **params)

    def __init__(
        self,
        url: str,
        *,
        key: "bytes | Signer",
        password: Callable[[], str] | None = None,
        build_schema: int = SCHEMA_NUMBER,
        on_lease_lost: Callable[[], None] | None = None,
        writer: bool = True,
        shapes: "Shapes | None" = None,
        anchor_file: Path | None = None,
    ):
        self._signer = as_signer(key)
        # Each kind's current and readable shape (AR-26); every kind is at shape 1 until a
        # release registers another.
        self.shapes: Shapes = shapes if shapes is not None else FirstShapes()
        # A local, restore-independent anchor journal for development and test. In
        # production the anchors go to the monitoring service (06-SPECS 5 item 4).
        self._anchor_file = anchor_file
        # Called after the outermost transaction commits; never after a rollback.
        self.after_commit: Callable[[], None] | None = None
        self._target = parse_url(url)
        self._password = password
        self._build_schema = build_schema
        self._on_lease_lost = on_lease_lost
        self.lock = threading.RLock()
        self.closed = False
        self._writer = False
        self._depth = 0
        self._store_id = ""
        self._lease = DatabaseLease(self)
        self.schedule = Schedule(self._run, postgres=True)
        try:
            self._db = connect(self._target, password)
        except StoreUnavailable:
            raise
        except Exception as error:
            raise StoreUnavailable("The database could not be reached.") from error
        try:
            self._check_schema()
            if writer:
                self.acquire_lease()
            identity = self.get(*IDENTITY, required=False)
            if identity is None:
                if not self._writer:
                    raise StoreUnavailable("A writer must create the store's identity first.")
                if self._db.run("SELECT 1 FROM documents LIMIT 1"):
                    raise Denied(INTEGRITY_FAILED, "The store requires a reviewed migration.", 409)
                identity = {"id": uuid4().hex}
                with self.write() as tx:
                    tx.put(*IDENTITY, identity)
            self._store_id = identity["id"]
        except BaseException:
            self._db.close()
            raise

    # Schema and lease ---------------------------------------------------------------

    def _check_schema(self) -> None:
        try:
            rows = self._db.run("SELECT number, oldest_supported FROM studio_schema WHERE id = 1")
        except Exception as error:
            raise StoreUnavailable(
                "The database has no Studio schema. Run the migration."
            ) from error
        if not rows:
            raise StoreUnavailable("The database has no Studio schema. Run the migration.")
        number, oldest = rows[0]
        if not oldest <= self._build_schema <= number:
            raise StoreUnavailable(
                f"This build needs schema {self._build_schema}; "
                f"the database supports {oldest} to {number}."
            )
        self._schema = int(number)

    def schema_number(self) -> int:
        return self._schema

    @property
    def lease(self) -> DatabaseLease:
        return self._lease

    def acquire_lease(self) -> bool:
        """Ask for the lease once. A standby calls this every second."""
        with self.lock:
            if self._writer:
                return True
            [[held]] = self._db.run("SELECT pg_try_advisory_lock(:key)", key=LEASE_KEY)
            self._writer = bool(held)
            if self._writer:
                self.schedule.recover()
            return self._writer

    def release_lease(self) -> None:
        """On a stop signal: after the transaction in hand, give the lease up."""
        with self.lock:
            if self._writer and not self.closed:
                self._db.run("SELECT pg_advisory_unlock(:key)", key=LEASE_KEY)
            self._writer = False

    def _lost(self, error: BaseException) -> None:
        self._writer = False
        self.closed = True
        try:
            self._db.close()
        except Exception:
            pass
        try:
            if self._on_lease_lost is not None:
                self._on_lease_lost()
        finally:
            # Whatever the stop hook does, the caller learns that nothing more was written.
            raise LeaseLost("The writer's database connection was lost.") from error

    def _run(self, statement: str, **params: Any) -> list[list[Any]]:
        try:
            rows: list[list[Any]] = self._db.run(statement, **params)
            return rows
        except Exception as error:
            if _connection_lost(error) and self._writer:
                self._lost(error)
            raise

    # Signing ------------------------------------------------------------------------

    def _namespace(self, kind: str, key: str, team: str) -> str:
        return "" if (kind, key, team) == IDENTITY else self._store_id

    def _sign(self, kind: str, key: str, team: str, body: Any, sequence: int = 0) -> str:
        return self._signer.sign(kind, key, team, body, self._namespace(kind, key, team), sequence)

    # Documents ----------------------------------------------------------------------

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
        with self.lock:
            rows = self._run(
                "SELECT body, digest FROM documents WHERE kind=:kind AND id=:key AND team=:team",
                kind=kind,
                key=key,
                team=team,
            )
        if not rows:
            return None
        return self._checked(kind, key, team, rows[0][0], rows[0][1])

    def shape(self, kind: str, key: str, team: str) -> int | None:
        """The verified stored shape of a document, or None when absent."""
        with self.lock:
            rows = self._run(
                "SELECT body, digest FROM documents WHERE kind=:kind AND id=:key AND team=:team",
                kind=kind,
                key=key,
                team=team,
            )
        if not rows:
            return None
        return stored_shape(self._stored(kind, key, team, rows[0][0], rows[0][1])[0])

    def _verified(self, kind: str, key: str, team: str, text: str, check: str) -> dict[str, Any]:
        return self._checked(kind, key, team, text, check)[0]

    def _checked(
        self, kind: str, key: str, team: str, text: str, check: str
    ) -> tuple[dict[str, Any], str, int]:
        """The verified product body at its kind's current shape, the key's name and the
        bound sequence. The shape is read only after the check verifies."""
        stored, name, sequence = self._stored(kind, key, team, text, check)
        identity = (kind, key, team) == IDENTITY
        return for_reading(self.shapes, kind, stored, identity=identity), name, sequence

    def _stored(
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
        query = "SELECT seq, id FROM documents WHERE kind=:kind AND team=:team"
        params: dict[str, Any] = {"kind": kind, "team": team, "limit": limit + 1}
        if cursor is not None:
            query += " AND seq < :cursor"
            params["cursor"] = int(cursor)
        if status is not None:
            query += " AND status = :status"
            params["status"] = status
        with self.lock:
            rows = self._run(query + " ORDER BY seq DESC LIMIT :limit", **params)
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(tuple(key for _, key in rows), str(rows[-1][0]) if more else None)

    def keys(
        self, kind: str, team: str, limit: int = 100, *, prefix: str | None = None
    ) -> list[str]:
        query = "SELECT id FROM documents WHERE kind=:kind AND team=:team"
        params: dict[str, Any] = {"kind": kind, "team": team}
        if prefix is not None:
            query += " AND left(id, :length) = :prefix"
            params.update(length=len(prefix), prefix=prefix)
        query += " ORDER BY seq DESC"
        if limit >= 0:
            query += " LIMIT :limit"
            params["limit"] = limit
        with self.lock:
            return [row[0] for row in self._run(query, **params)]

    # Writes -------------------------------------------------------------------------

    def _require_writer(self) -> None:
        if not self._writer or self.closed:
            raise Denied(NOT_WRITER, "This Studio is a standby. Try again shortly.", 503)

    @contextmanager
    def write(self) -> Iterator["_Transaction"]:
        """On a standby the transaction reads, and refuses at its first change, so a block
        that finds nothing to change (a sign-in whose roles are unchanged) still works."""
        delivery: Callable[[], None] | None = None
        with self.lock:
            if self.closed:
                self._require_writer()
            if not self._writer:
                yield _Transaction(self)
                return
            if self._depth:
                self._depth += 1
                try:
                    yield _Transaction(self)
                finally:
                    self._depth -= 1
                return
            self._run("BEGIN")
            self.schedule.begin()
            self._depth = 1
            try:
                yield _Transaction(self)
                # A deferred constraint can also abort the write at commit.
                self._depth = 0
                self._run("COMMIT")
            except BaseException:
                self.schedule.rolled_back()
                self._depth = 0
                if not self.closed:
                    try:
                        self._db.run("ROLLBACK")
                    except Exception as error:
                        if _connection_lost(error):
                            self._lost(error)
                        raise
                raise
            else:
                self.schedule.committed()
                delivery = self.after_commit
        # After the lock is released, so the audit notification never holds the store.
        if delivery is not None:
            delivery()

    @property
    def in_transaction(self) -> bool:
        return self._depth > 0

    def open_anchors(self) -> AnchorStream:
        """The independent audit anchor stream. Without one the Studio does not start."""
        if self._anchor_file is None:
            raise StoreUnavailable("No independent audit anchor stream is set for this store.")
        anchors = LocalAnchors(self._anchor_file)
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
        query, params = "SELECT kind, id, team, digest FROM documents", {}
        if kind is not None:
            query += " WHERE kind=:kind"
            params["kind"] = kind
        with self.lock:
            rows = self._run(query + " ORDER BY seq", **params)
        for row in rows:
            yield row[0], row[1], row[2], row[3]

    def _write(
        self, kind: str, key: str, team: str, body: Any, *, replace: bool, sequence: int = 0
    ) -> None:
        self._require_writer()
        sequence = bound_sequence(self.signed, kind, key, team, body, sequence, replace=replace)
        stored, shape = for_writing(self.shapes, kind, body, identity=(kind, key, team) == IDENTITY)
        refuse_unstorable(stored)
        text = encoded(stored)
        status, not_before, waits_for = (
            _derived(body) if isinstance(body, Mapping) else (None, None, None)
        )
        statement = (
            "INSERT INTO documents (kind, id, team, body, data, digest, status, changed_at, "
            "not_before, waits_for, shape) VALUES (:kind, :key, :team, :body, "
            "CAST(:data AS jsonb), :digest, :status, now(), CAST(:not_before AS timestamptz), "
            ":waits_for, :shape)"
        )
        if replace:
            statement += (
                " ON CONFLICT (kind, id, team) DO UPDATE SET body=excluded.body, "
                "data=excluded.data, digest=excluded.digest, status=excluded.status, "
                "changed_at=excluded.changed_at, not_before=excluded.not_before, "
                "waits_for=excluded.waits_for, shape=excluded.shape, claimed_by=NULL"
            )
        params = {
            "kind": kind,
            "key": key,
            "team": team,
            "body": text,
            "data": text,
            "digest": self._sign(kind, key, team, stored, sequence),
            "shape": shape,
            "status": status,
            "not_before": not_before,
            "waits_for": waits_for,
        }
        if replace:
            self._run(statement, **params)
            self.schedule.written(kind, key, team, body)
            return
        self._run("SAVEPOINT studio_insert")
        try:
            self._run(statement, **params)
        except Exception as error:
            if self.closed:
                raise
            self._run("ROLLBACK TO SAVEPOINT studio_insert")
            if _code(error) == _UNIQUE_VIOLATION:
                raise Denied(DOCUMENT_EXISTS, "This record already exists.", 409) from None
            raise
        self._run("RELEASE SAVEPOINT studio_insert")
        self.schedule.written(kind, key, team, body)

    # Checkpoints --------------------------------------------------------------------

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
            rows = self._run(
                "SELECT id FROM documents WHERE kind=:kind AND team=:team "
                "AND left(id, :length) = :prefix ORDER BY seq",
                kind=_CHECKPOINT,
                team=team,
                length=len(prefix),
                prefix=prefix,
            )
        return [key[len(prefix) :] for (key,) in rows]

    def delete_checkpoints(self, team: str, run_id: str) -> None:
        prefix = self._checkpoint_key(run_id, "")
        with self.write() as tx:
            self._require_writer()
            self._run(
                "DELETE FROM documents WHERE kind=:kind AND team=:team "
                "AND left(id, :length) = :prefix",
                kind=_CHECKPOINT,
                team=team,
                length=len(prefix),
                prefix=prefix,
            )
            checkpoint_lifecycle.delete_head(tx, team, run_id)

    # The run queue ------------------------------------------------------------------

    def queued(self, team: str, statuses: Sequence[str]) -> Iterator[str]:
        for run_id, _ in self._queue(statuses, team):
            yield run_id

    def queued_everywhere(
        self, statuses: Sequence[str] = PENDING_RUN_STATUSES
    ) -> Iterator[tuple[str, str]]:
        yield from self._queue(statuses, None)

    def _queue(self, statuses: Sequence[str], team: str | None) -> list[tuple[str, str]]:
        # A row whose status column is empty has a body without a readable status; it is
        # counted, as on SQLite, because its status is unknown.
        query = (
            "SELECT id, team FROM documents WHERE kind='run' "
            "AND (status = ANY(CAST(:statuses AS text[])) OR status IS NULL)"
        )
        params: dict[str, Any] = {"statuses": list(statuses)}
        if team is not None:
            query += " AND team=:team"
            params["team"] = team
        with self.lock:
            rows = self._run(query + " ORDER BY seq", **params)
        return [(run_id, owner) for run_id, owner in rows]

    def claim_next(self, worker: str, now: str) -> Claim | None:
        """One atomic statement: the oldest unclaimed claimable run whose not-before time
        has passed is marked as claimed by ``worker``. Never hands one run to two claims."""
        self._require_writer()
        with self.write():
            rows = self.schedule.claim(worker, now)
        if not rows:
            return None
        run_id, team, text, check = rows[0]
        return Claim(run_id, team, self._verified("run", run_id, team, text, check))

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self._writer = False
            try:
                self._db.close()
            except Exception:
                pass


class _Transaction:
    def __init__(self, store: PostgresStore):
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
        self._store._require_writer()
        self._store._run(
            "DELETE FROM documents WHERE kind=:kind AND id=:key AND team=:team",
            kind=kind,
            key=key,
            team=team,
        )
        self._store.schedule.deleted(kind, key, team)
