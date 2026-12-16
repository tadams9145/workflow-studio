"""The storage interface (``06-SPECS.md`` section 2.1 item 8; lanes 7B1, 7B2, 7J and 7E).

This is the one canonical contract. ``workflow_studio_server.store.interface`` re-exports it and adds
nothing. It imports only the standard library, so the store package, the runtime and the
recording code can all import it without a cycle.

One interface sits between the product and the database. It keeps the document model: one
table of documents, each with a kind, an ID, a workspace, a body and a signed check. The
names follow the code: ``team`` is the workspace, ``put`` is the signed insert-or-update,
``insert`` is the insert-only write, and ``get`` keeps ``Studio.get``'s ``required`` flag and
its ``unavailable`` and ``integrity_failed`` refusals.

Lane 7B1 implements this on SQLite, lane 7B2 on PostgreSQL and lane 7J in memory. Neither adds
a method without the architect.

**Transactions.** ``Store.write()`` opens a write transaction. Opening one while one is open
on this store joins it, and the outermost opener ends it: it commits when its block exits
normally and rolls back on any exception. ``after_commit``, when set, runs once after the
outermost commit and never after a rollback (lane 7E flushes audit anchors there).
``in_transaction`` says whether a transaction is open. ``lock`` serialises use of the store's
connection inside this process. It is held only around local statements, never across a
call that leaves the process.

**Signing.** A store is made with one key (bytes) or a ``Signer``. Lane 7E's ``KeyRing`` is a
``Signer``. ``put`` and ``insert`` take ``sequence=``, the audit record's sequence number,
which the signer binds into the row's check; 0 binds none, and a single bare key refuses any
other value. ``signed`` returns a verified body with the name of the key that signed it and
the bound sequence.

**Shapes (AR-26; section 2.2 item 8).** Every document body carries a shape number for its
kind, under the reserved top-level key ``$shape`` of the body as stored. A body with no
``$shape`` is shape 1, so every record written before this contract, and every kind still at
its first shape, keeps its exact body text and check: nothing is rewritten and no recorded
digest moves. Above shape 1 the key is present, an integer of 2 or more; any other value is
``integrity_failed``. The row's check is computed over the stored body, so the shape is
signed with it and is read only after the check verifies.

Product code never sees the key. The store strips it on read and adds it on write, because
the server's records are read through strict models that refuse unknown fields. A product
body that carries ``$shape`` itself is refused with ``body_refused``. The store is made with
a ``Shapes`` registry, as it is with a signer: it writes each kind's ``current`` shape;
reading an older shape asks the registry to upgrade the body in memory; reading a shape above
the kind's ``readable`` one is refused with ``shape_unsupported`` and never guessed at.

A new shape ships in two releases, as section 2.2 item 7 asks of every breaking change. The
first teaches readers the new shape (``readable`` rises; ``current`` does not). The next
writes it. So the build before always reads what the build after writes. A task inside the
writer rewrites old rows in batches when a release needs it, through ``put``, with audit
records at its start and end. The migration job never changes a body or its check. A store
may keep the shape in a column derived from the body in the same write (AR-29), for finding
rows to rewrite; the body stays the authority.
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Literal, Protocol, overload, runtime_checkable

# Every list is paged newest first, 50 to a page (section 2.2 item 5).
PAGE_SIZE = 50

# Statuses a run can hold while it still needs the worker or a person.
PENDING_RUN_STATUSES: tuple[str, ...] = ("queued", "running", "recovering", "awaiting_review")
# Statuses the worker may claim.
CLAIMABLE_RUN_STATUSES: tuple[str, ...] = ("queued", "recovering")

# Refusal codes the store raises as ``Denied``. The first two exist today.
UNAVAILABLE = "unavailable"  # 404: no such document in this workspace
INTEGRITY_FAILED = "integrity_failed"  # 409: the row's check does not verify
DOCUMENT_EXISTS = "document_exists"  # 409: an insert that must not overwrite found a row
NOT_WRITER = "not_writer"  # 503 with a retry time: this process does not hold the lease
BODY_REFUSED = "body_refused"  # 422: an unstorable body (2.2 item 1), or one with ``$shape``
SHAPE_UNSUPPORTED = "shape_unsupported"  # 409: a shape newer than this build can read

SHAPE_KEY = "$shape"
FIRST_SHAPE = 1


@dataclass(frozen=True)
class KindShape:
    """The shape a kind is written at, and the newest shape this build can read."""

    current: int = FIRST_SHAPE
    readable: int = FIRST_SHAPE

    def __post_init__(self) -> None:
        if not FIRST_SHAPE <= self.current <= self.readable:
            raise ValueError("A kind is written at a shape it can read, from shape 1.")


class Shapes(Protocol):
    """Each kind's shapes, and how to bring an older body up to the current shape."""

    def of(self, kind: str) -> KindShape: ...

    def upgrade(self, kind: str, shape: int, body: dict[str, Any]) -> dict[str, Any]:
        """The body at ``of(kind).current``. Called only for an older shape."""
        ...


class FirstShapes:
    """Every kind at shape 1, as every kind is today. Nothing ever needs upgrading."""

    def of(self, kind: str) -> KindShape:
        return KindShape()

    def upgrade(self, kind: str, shape: int, body: dict[str, Any]) -> dict[str, Any]:
        raise ValueError("No kind has an older shape.")


def stored_body(body: Mapping[str, Any], shape: int) -> dict[str, Any]:
    """The body as stored for a shape. Shape 1 is stored exactly as given."""
    if SHAPE_KEY in body:
        raise ValueError("A product body may not carry the reserved shape key.")
    if type(shape) is not int or shape < FIRST_SHAPE:
        raise ValueError("A shape is a whole number from 1.")
    return dict(body) if shape == FIRST_SHAPE else {**body, SHAPE_KEY: shape}


def split_stored(stored: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    """(shape, product body) of a verified stored body. Raises ``ValueError`` on a bad shape."""
    if SHAPE_KEY not in stored:
        return FIRST_SHAPE, dict(stored)
    shape = stored[SHAPE_KEY]
    if type(shape) is not int or shape <= FIRST_SHAPE:
        raise ValueError("The stored shape is malformed.")
    return shape, {key: value for key, value in stored.items() if key != SHAPE_KEY}


@dataclass(frozen=True)
class Page:
    """One page of keys, newest first. ``cursor`` is None on the last page; nothing is cut off."""

    keys: tuple[str, ...]
    cursor: str | None


@dataclass(frozen=True)
class Claim:
    """A run handed to exactly one worker by an atomic claim (section 2.2 item 4)."""

    run_id: str
    team: str
    body: Mapping[str, Any]


@runtime_checkable
class Signer(Protocol):
    """Signs and verifies row checks. Lane 7E's ``KeyRing`` implements it (SE-04)."""

    def sign(
        self, kind: str, identity: str, team: str, body: Any, namespace: str, sequence: int = 0
    ) -> str: ...

    def verify(
        self, kind: str, identity: str, team: str, body: Any, namespace: str, signature: str
    ) -> tuple[str, int]:
        """The signing key's name and the bound sequence. Raises ``ValueError`` on failure."""
        ...


class Lease(Protocol):
    """The store's lease. On SQLite it is the file lock and is always held (2.1 item 8)."""

    @property
    def held(self) -> bool: ...

    def retry_after_seconds(self) -> int:
        """How long a refused writer should wait before repeating (section 2.2 item 6)."""
        ...


class WriteTransaction(Protocol):
    """The write side of an open transaction. Its reads see its own writes.

    There is one signed write path (item 3). A decision and the requeue of its run are written
    in one of these (item 4).
    """

    def get(
        self, kind: str, key: str, team: str, required: bool = True
    ) -> dict[str, Any] | None: ...

    def list_page(
        self,
        kind: str,
        team: str,
        *,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> Page: ...

    def put(
        self, kind: str, key: str, team: str, body: Mapping[str, Any], *, sequence: int = 0
    ) -> None:
        """Sign and insert, or replace an existing document."""
        ...

    def insert(
        self, kind: str, key: str, team: str, body: Mapping[str, Any], *, sequence: int = 0
    ) -> None:
        """Sign and insert. Refuses with ``document_exists`` rather than overwrite."""
        ...

    def delete(self, kind: str, key: str, team: str) -> None: ...


class Store(Protocol):
    """The whole interface the ``Studio`` is handed when it is made (section 2.1 item 9)."""

    after_commit: Callable[[], None] | None

    @property
    def lock(self) -> AbstractContextManager[Any]: ...

    # Verified reads ------------------------------------------------------------------

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[True] = True
    ) -> dict[str, Any]: ...

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[False]
    ) -> dict[str, Any] | None: ...

    def get(self, kind: str, key: str, team: str, required: bool = True) -> dict[str, Any] | None:
        """The verified product body at its kind's current shape, without ``$shape``."""
        ...

    def signed(self, kind: str, key: str, team: str) -> tuple[dict[str, Any], str, int] | None:
        """(body, signing key's name, bound sequence), or None when absent. The body is as
        ``get`` returns it. Refuses with ``integrity_failed`` when the check does not verify."""
        ...

    def shape(self, kind: str, key: str, team: str) -> int | None:
        """The verified stored shape of a document, or None when absent. For the rewrite task."""
        ...

    def list_page(
        self,
        kind: str,
        team: str,
        *,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> Page:
        """Keys of one kind, newest first by sequence number, optionally of one status."""
        ...

    def keys(
        self, kind: str, team: str, limit: int = 100, *, prefix: str | None = None
    ) -> list[str]:
        """Keys newest first, unverified; ``limit=-1`` is all. The unpaged listing as built,
        whose callers move to ``list_page`` when the list routes are paged."""
        ...

    def rows(self, kind: str | None = None) -> Iterator[tuple[str, str, str, str]]:
        """(kind, ID, team, check) of every row, oldest first, without verifying bodies.
        For whole-store audits and re-signing (lane 7E)."""
        ...

    def journal_head(self, team: str) -> tuple[str, str] | None:
        """Newest (kind, key) across both audit kinds. Verify the body before using it."""
        ...

    def journal_range(
        self,
        team: str,
        *,
        after: str = "seq_",
        before: str = "seq`",
        reverse: bool = False,
        limit: int = 100,
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """Up to 100 (kind, key, verified body) in journal order, both bounds exclusive."""
        ...

    def journal_count(self, team: str) -> int:
        """All rows across both journal kinds, including malformed keys."""
        ...

    def journal_prefix_length(self, team: str, through: str) -> int:
        """Number of unique, canonical positions through an inclusive checkpoint."""
        ...

    def journal_teams(self) -> list[str]:
        """Workspaces with journal rows of either kind."""
        ...

    def related_keys(self, kind: str, team: str, run_id: str) -> Iterator[str]:
        """Keys of verified request or attachment download bindings for one run."""
        ...

    # Writes --------------------------------------------------------------------------

    def write(self) -> AbstractContextManager[WriteTransaction]:
        """Open or join a write transaction. Refuses with ``not_writer`` without the lease."""
        ...

    @property
    def in_transaction(self) -> bool: ...

    # Checkpoints, replacing the saver's own insert-or-update and key pattern query -----

    def put_checkpoint(
        self, team: str, run_id: str, checkpoint_id: str, body: Mapping[str, Any]
    ) -> None: ...

    def get_checkpoint(
        self, team: str, run_id: str, checkpoint_id: str
    ) -> dict[str, Any] | None: ...

    def checkpoint_ids(self, team: str, run_id: str) -> Sequence[str]:
        """Oldest first, by sequence number."""
        ...

    def delete_checkpoints(self, team: str, run_id: str) -> None:
        """The checkpoints of a finished run are deleted when it ends (section 2.2 item 10)."""
        ...

    # The run queue, the claim and the lease ------------------------------------------

    def queued(self, team: str, statuses: Sequence[str]) -> Iterator[str]:
        """Run IDs of one workspace in those statuses, oldest first."""
        ...

    def queued_everywhere(
        self, statuses: Sequence[str] = PENDING_RUN_STATUSES
    ) -> Iterator[tuple[str, str]]:
        """(run ID, team) across every workspace, oldest first. Recovery and the worker serve
        every workspace in one process."""
        ...

    def claim_next(self, worker: str, now: str) -> Claim | None:
        """Claim the next run whose not-before time has passed, atomically, or None."""
        ...

    @property
    def lease(self) -> Lease: ...

    def schema_number(self) -> int: ...

    def close(self) -> None: ...
