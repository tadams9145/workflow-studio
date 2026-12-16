"""AR-22. Delete transient graph state only after its synchronous writer has returned.

The terminal transition and the cleanup marker commit together. A marker is a signed,
content-free work item in the store's private partition, keyed by workspace and run.
The lease fences other processes. The in-flight set also protects the final flush from
other work_next calls in this process. A new writer has no such flushes in flight.
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from functools import cache
from importlib.metadata import version
from typing import TYPE_CHECKING, Any, Protocol

from . import __version__, recording
from .contracts import Denied, digest
from .interfaces.storage import PAGE_SIZE, WriteTransaction

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

LAYOUT = 2
EXECUTOR = 2
LIBRARIES = ("langgraph", "langgraph-checkpoint", "langchain-core")
TERMINAL = {"completed", "rejected", "blocked"}
_PENDING = "checkpoint_cleanup"
_PRIVATE = "_store"
_PROGRESS = ("checkpoint_backfill", "terminal_heads", _PRIVATE)
_UNVERIFIABLE = {
    "integrity_failed",
    "checkpoint_integrity",
    "worker_fenced",
    "shape_unsupported",
    "unavailable",
}


def _compatible(execution: Mapping[str, Any]) -> bool:
    # A pre-stamp executor 1 run remains readable after the dispatch upgrade to 2.
    # An admission stamp stays immutable when that transition happens on a resumed run.
    version = execution.get("version")
    if type(version) is not int or version not in (1, 2) or version > EXECUTOR:
        return False
    if "checkpoint" not in execution:
        return True
    stamp = execution["checkpoint"]
    return (
        isinstance(stamp, dict)
        and type(stamp.get("layout")) is int
        and stamp["layout"] == LAYOUT
        and type(stamp.get("executor")) is int
        and stamp["executor"] in (1, 2)
        and stamp["executor"] <= version
    )


def require_compatible(execution: Mapping[str, Any]) -> None:
    if not _compatible(execution):
        raise Denied(
            "shape_unsupported",
            "This run needs a compatible workflow executor and checkpoint layout.",
            409,
        )


def _protected(run: Mapping[str, Any]) -> bool:
    # Legacy terminal markers can predate the version fields. Never delete evidence
    # for an explicitly incompatible version, even if a marker was already present.
    execution = run.get("_execution", {})
    return ("version" in execution or "checkpoint" in execution) and not _compatible(execution)


@cache
def _versions() -> dict[str, str]:
    return {name: version(name) for name in LIBRARIES}


def admission(executor: int) -> dict[str, Any]:
    return {"build": __version__, "layout": LAYOUT, "executor": executor, **_versions()}


def _marker(team: str, run_id: str, run: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "team": team,
        "run_id": run_id,
        "epoch": run["_execution"]["epoch"],
        "release_digest": run["release_digest"],
    }


class _Documents(Protocol):
    def put(self, kind: str, key: str, team: str, body: Mapping[str, Any]) -> None: ...

    def delete(self, kind: str, key: str, team: str) -> None: ...


def mark(tx: _Documents, team: str, run_id: str, run: Mapping[str, Any]) -> None:
    """Called in the signed run write, including rejection, expiry and worker failures."""
    if run.get("_execution") and run.get("status") in TERMINAL and not _protected(run):
        tx.put(_PENDING, digest([team, run_id]), _PRIVATE, _marker(team, run_id, run))


def delete_head(tx: _Documents, team: str, run_id: str) -> None:
    """Join the deletion of the records (which embed the pending writes), also at retention."""
    tx.delete("checkpoint_head", run_id, team)
    tx.delete(_PENDING, digest([team, run_id]), _PRIVATE)


@contextmanager
def flushing(s: "WorkflowRuntime", team: str, run_id: str) -> Iterator[None]:
    with s.lock:
        require_compatible(s.get("run", run_id, team)["_execution"])
        s._checkpoint_flushes.add((team, run_id))
    try:
        yield
    finally:
        with s.lock:
            s._checkpoint_flushes.discard((team, run_id))


def delete(s: "WorkflowRuntime", team: str, run_id: str, epoch: int) -> None:
    """Explicit saver deletion is terminal-only, scoped, fenced and repeatable."""
    with s.lock:
        if s.closed or not s.store.lease.held or (team, run_id) in s._checkpoint_flushes:
            raise Denied("worker_fenced", "This worker cannot delete the checkpoint.", 409)
        with s.store.write() as tx:
            run = s.get("run", run_id, team)
            if run.get("_execution", {}).get("epoch") != epoch or run.get("status") not in TERMINAL:
                raise Denied("worker_fenced", "This worker cannot delete the checkpoint.", 409)
            if _protected(run):
                require_compatible(run["_execution"])
            pending = tx.get(_PENDING, digest([team, run_id]), _PRIVATE, required=False)
            if (
                not run_id
                or "." in run_id
                or run.get("id") != run_id
                or run.get("team") != team
                or (pending is not None and pending != _marker(team, run_id, run))
            ):
                raise Denied("checkpoint_integrity", "The cleanup does not match this run.", 409)
            s.store.delete_checkpoints(team, run_id)
            s._boundary("checkpoint_cleanup_deleted", run_id)


def finish(s: "WorkflowRuntime", team: str, run_id: str, epoch: int) -> None:
    """A normal graph return or handled worker failure may have committed a terminal run."""
    with s.lock:
        if s.closed or not s.store.lease.held:
            return
        pending = s.get(_PENDING, digest([team, run_id]), _PRIVATE, required=False)
        if pending is not None and pending.get("epoch") == epoch:
            delete(s, team, run_id, epoch)


def _legacy_marker(
    s: "WorkflowRuntime", tx: WriteTransaction, team: str, run_id: str
) -> dict[str, Any] | None:
    # The index supplies hints. Recheck all identities from signed values, in the
    # transaction which will queue the marker. Do not change a run or its result.
    if not run_id or "." in run_id or (team, run_id) in s._checkpoint_flushes:
        return None
    if s.audit_chain.status(team) != "ok":
        return None
    if tx.get(_PENDING, digest([team, run_id]), _PRIVATE, required=False) is not None:
        return None
    run = tx.get("run", run_id, team, required=False)
    if (
        not run
        or run.get("status") not in TERMINAL
        or run.get("id") != run_id
        or run.get("team") != team
        or not isinstance(run.get("release_digest"), str)
        or not isinstance(run.get("_execution"), dict)
        or type(run["_execution"].get("epoch")) is not int
        or not _compatible(run["_execution"])
    ):
        return None
    head = tx.get("checkpoint_head", run_id, team)
    key = head.get("id") if head else None
    if not isinstance(key, str) or not key or len(key) > 128 or "." in key:
        return None
    checkpoint = s.store.get_checkpoint(team, run_id, key)
    if (
        not checkpoint
        or checkpoint.get("run_id") != run_id
        or checkpoint.get("release_digest") != run["release_digest"]
        or not isinstance(checkpoint.get("checkpoint"), dict)
        or checkpoint["checkpoint"].get("id") != key
    ):
        return None
    return _marker(team, run_id, run)


def _backfill(s: "WorkflowRuntime") -> bool:
    """Seek one page across workspaces. A writer restart resumes at the signed cursor."""
    from .store.pricing_jobs import seek

    with s.store.write() as tx:
        progress = tx.get(*_PROGRESS, required=False)
        after = (progress["run_id"], progress["team"]) if progress else None
        page = seek(s.store, "checkpoint_head", after=after, limit=PAGE_SIZE)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for run_id, team in page:
            try:
                marker = _legacy_marker(s, tx, team, run_id)
            except Denied as error:
                if error.code not in _UNVERIFIABLE:
                    raise
                continue
            if marker is not None:
                grouped.setdefault(team, []).append(marker)
        for team, markers in grouped.items():
            task = digest(markers)
            recording.change(
                s, team, "studio", "start_upgrade", _PROGRESS[0], task, task, actor_kind="system"
            )
            for marker in markers:
                tx.insert(_PENDING, digest([team, marker["run_id"]]), _PRIVATE, marker)
                s._boundary("checkpoint_backfill_queued", marker["run_id"])
            recording.change(
                s, team, "studio", "end_upgrade", _PROGRESS[0], task, task, actor_kind="system"
            )
        if len(page) == PAGE_SIZE:
            tx.put(*_PROGRESS, {"run_id": page[-1][0], "team": page[-1][1]})
            return True
        if progress:
            tx.delete(*_PROGRESS)
        return False


def drain(s: "WorkflowRuntime") -> bool:
    """Recover one page on takeover and on subsequent passes, including non-graph closures."""
    with s.lock:
        if s.closed or not s.store.lease.held:
            return False
        if getattr(s, "_checkpoint_upgrade_pending", False):
            s._checkpoint_upgrade_pending = _backfill(s)
        page = s.store.list_page(_PENDING, _PRIVATE, cursor=s._checkpoint_cursor)
        s._checkpoint_cursor = page.cursor
        changed = False
        for key in page.keys:
            try:
                pending = s.get(_PENDING, key, _PRIVATE)
                team, run_id = pending.get("team"), pending.get("run_id")
                if (
                    not isinstance(team, str)
                    or not isinstance(run_id, str)
                    or type(pending.get("epoch")) is not int
                    or key != digest([team, run_id])
                    or (team, run_id) in s._checkpoint_flushes
                    or s.audit_chain.status(team) != "ok"
                ):
                    continue
                delete(s, team, run_id, pending["epoch"])
            except Denied as error:
                # Keep damaged or stale evidence for inspection. It must not prevent
                # recovery of unrelated teams. A lost writer or store error still stops us.
                if error.code not in _UNVERIFIABLE:
                    raise
                continue
            changed = True
        return (
            changed or page.cursor is not None or getattr(s, "_checkpoint_upgrade_pending", False)
        )
