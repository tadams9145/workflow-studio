"""Rewrite signed documents to the writer's current shapes in committed batches."""

from itertools import batched
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from . import recording
from .contracts import Denied, Wire, digest
from .interfaces.storage import FIRST_SHAPE, FirstShapes, Shapes, WriteTransaction
from .store import IDENTITY
from .store.audit import JOURNAL_KINDS

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

DEFAULT_BATCH_SIZE = 100
_PROGRESS = ("row_upgrade", "progress", "_store")
_OPERATOR_TEAM = "lab"


class _Progress(Wire):
    task: str
    rewritten: int
    targets: dict[str, int]
    running: bool = True


def _read_progress(s: "WorkflowRuntime") -> _Progress | None:
    record = s.store.get(*_PROGRESS, required=False)
    if record is None:
        return None
    progress = _Progress.model_validate(record)
    return progress if progress.running else None


def _audit(s: "WorkflowRuntime", action: str, progress: _Progress) -> None:
    # The writer's audit records are written by the Studio that owns the chain.
    recording.change(
        s,
        _OPERATOR_TEAM,
        "studio",
        action,
        "row_upgrade",
        progress.task,
        digest(progress.model_dump()),
        actor_kind="system",
    )


def _verify_authority(
    tx: WriteTransaction,
    kind: str,
    key: str,
    team: str,
    body: dict[str, Any],
    sequence: int,
) -> None:
    if not sequence:
        return
    for journal in JOURNAL_KINDS:
        entry = tx.get(journal, recording.entry_id(sequence), team, required=False)
        if entry is None:
            continue
        expected = {"kind": kind, "id": key, "digest": recording.authority_digest(kind, body)}
        if expected in entry["changes"]:
            return
    raise Denied(
        "integrity_failed",
        "A row upgrade would invalidate its historical audit binding.",
        409,
    )


def rewrite(s: "WorkflowRuntime", shapes: Shapes, *, batch_size: int = DEFAULT_BATCH_SIZE) -> int:
    """Resume a writer task, using verified persisted shapes as its restart boundary."""
    if not 1 <= batch_size <= 1000:
        raise ValueError("The row upgrade batch must contain 1 to 1000 rows.")
    if type(shapes) is FirstShapes or not s.store.lease.held:
        return 0
    if any(s.audit_chain.status(team) != "ok" for team in s.audit_chain.teams()):
        return 0

    with s.lock:
        progress = _read_progress(s)
        if progress and any(
            shapes.of(kind).current < target for kind, target in progress.targets.items()
        ):
            # A writer rolled back to the earlier readable release can serve already
            # upgraded rows. It cannot finish the newer release's rewrite.
            return 0
        # Remember the requested shapes even when a failure prevents reaching one of
        # the kinds. An earlier readable writer must leave that entire task resumable.
        kinds = {kind for kind, key, team, _ in s.store.rows() if (kind, key, team) != IDENTITY}
        targets = {
            kind: current for kind in kinds if (current := shapes.of(kind).current) > FIRST_SHAPE
        }
        if progress is not None:
            progress.targets.update(targets)
        rewritten = 0
        candidates = (
            (kind, key, team, targets[kind])
            for kind, key, team, _ in s.store.rows()
            if kind in targets and (kind, key, team) != IDENTITY
        )
        for batch in batched(candidates, batch_size):
            with s.store.write() as tx:
                changed = 0
                for kind, key, team, target in batch:
                    persisted = s.store.shape(kind, key, team)
                    if persisted is None or persisted >= target:
                        continue
                    document = s.store.signed(kind, key, team)
                    if document is None:
                        continue
                    body, _, sequence = document
                    _verify_authority(tx, kind, key, team, body, sequence)
                    if progress is None:
                        progress = _Progress(task=uuid4().hex, rewritten=0, targets=targets)
                        _audit(s, "start_upgrade", progress)
                    tx.put(kind, key, team, body, sequence=sequence)
                    if s.store.shape(kind, key, team) != target:
                        raise Denied(
                            "integrity_failed",
                            "The writer and store use different row shapes.",
                            409,
                        )
                    changed += 1
                if changed and progress is not None:
                    progress.rewritten += changed
                    tx.put(*_PROGRESS, progress.model_dump())
            rewritten += changed
        if progress is not None:
            with s.store.write() as tx:
                progress.running = False
                _audit(s, "end_upgrade", progress)
                tx.put(*_PROGRESS, progress.model_dump())
        return rewritten
