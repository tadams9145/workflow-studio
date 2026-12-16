"""Bounded generic work on the single writer. Indexed hints never authorize a write."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import finance, freshness, recording, review_deadlines, reviews, versions
from .contracts import Denied, digest
from .health import Timing
from .store.due import schedule, stamp

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

BATCH_SIZE = 8
_SWEEP = timedelta(minutes=1)


def deadlines(s: "WorkflowRuntime") -> bool:
    """Under the lock, drain at most one batch per deadline. Revisit a backlog promptly."""
    index = schedule(s.store)
    now, holds = datetime.fromisoformat(s.clock()), s.hold_clock()
    sweep = index.dirty or index.next_sweep is None or now >= index.next_sweep
    sweep_holds = index.dirty or index.next_holds is None or holds >= index.next_holds
    due = sweep or index.more_reviews
    dispatching = bool(index.ready(stamp(holds)))
    changed = False
    if due or dispatching:
        changed = reviews.expire_waiting(s, sweep=due, dispatching=dispatching)
    if sweep:
        index.next_sweep = now + _SWEEP
    if sweep or index.more_retired:
        changed = versions.close_waiting(s) or changed
    if sweep_holds or index.more_holds:
        if sweep_holds:
            index.next_holds = holds + _SWEEP
        changed = s._close_source_waits() or changed
    index.dirty = False
    return changed or index.more_reviews or index.more_retired or index.more_holds


def _defer(s: "WorkflowRuntime", snapshot: freshness.Snapshot) -> None:
    """Only a still-current attempt may schedule a retry. Never advance the evidence pin."""
    from .runtime import source_retry_after

    snapshot.revalidate(s)
    run = snapshot.run
    retries = run.get("_refresh_retries", 0)
    run["_refresh_at"] = stamp(datetime.fromisoformat(s.clock()) + source_retry_after(retries))
    run["_refresh_retries"] = retries + 1
    s.put("run", run["id"], snapshot.team, run)


def _settle(s: "WorkflowRuntime", confirmation: freshness.Confirmation) -> None:
    """All affected pins and the next check, or the successor and closure, commit together."""
    snapshot = confirmation.snapshot
    run, team = snapshot.run, snapshot.team
    confirmation.validate(s, allow_changes=True)
    changes = [
        {
            "operation_id": source.operation.id,
            "before": source.pin["version"],
            "after": answer["version"],
        }
        for source, answer in confirmation.answers
        if freshness.moved(source, answer)
    ]
    if changes:
        versions._continue(s, team, run, changes)
        return
    for source, answer in confirmation.answers:
        finance.write(s, team, "receipt_source", source.receipt["id"], {**source.pin, **answer})
    assert snapshot.review is not None
    review_deadlines.schedule_refresh(s, team, run, snapshot.review["packet"])
    s.put("run", run["id"], team, run)


def _backfill(s: "WorkflowRuntime", team: str, run: dict[str, Any]) -> None:
    """Upgrade only a verified pending run, in one audited transaction. Never rewrite a packet."""
    saved = reviews.record(s, team, run["_review_id"])
    if saved["status"] != "pending" or saved["decision"] or s.audit_chain.status(team) != "ok":
        raise Denied("review_integrity", "This review cannot be scheduled.", 409)
    reviews.binding(s, team, run, saved)
    review_deadlines.schedule_refresh(s, team, run, saved["packet"])
    task = digest(["review_schedule", run["id"], saved["packet_digest"]])

    def audit(action: str) -> None:
        recording.change(
            s,
            team,
            "studio",
            action,
            "review_schedule",
            task,
            digest([task, action, run["_refresh_at"], run["_review_expires_at"]]),
            actor_kind="system",
        )

    with s.joined():
        audit("start_upgrade")
        s.put("run", run["id"], team, run)
        audit("end_upgrade")


def _capture_due(s: "WorkflowRuntime") -> tuple[freshness.Snapshot | None, bool]:
    """A process owns only one lease. Coalesce concurrent work until it settles or is fenced."""
    index = schedule(s.store)
    now = datetime.fromisoformat(s.clock())
    upgraded = False
    for key, team in index.refresh(now, BATCH_SIZE):
        if (key, team) in index.refreshing:
            continue
        try:
            run = s.get("run", key, team)
            if run["status"] != "awaiting_review" or run["id"] != key:
                continue
            if "_refresh_at" not in run:
                _backfill(s, team, run)
                upgraded = True
            if run["_refresh_at"] > stamp(now) or run.get("_finance"):
                continue
            snapshot = freshness.capture(s, team, key)
            if snapshot.review is None:
                continue
            if not s.broker_client.remote:
                versions.prepare_fixtures(s, team, run, snapshot.maximum_age)
            index.refreshing.add((key, team))
            return snapshot, upgraded
        except (Denied, KeyError, ValueError, TypeError):
            # A missing or unverified document can never authorize a broker call.
            continue
    return None, upgraded


def refresh(s: "WorkflowRuntime", timing: Timing) -> bool:
    """Run one stale review per pass. Network time is outside all lock and transaction scopes."""
    with timing.locked(s.lock):
        if s.closed or not s.store.lease.held:
            return False
        snapshot, upgraded = _capture_due(s)
    if snapshot is None:
        return upgraded
    index = schedule(s.store)
    try:
        try:
            answer = freshness.reread(s, snapshot, stale_only=True)
        except Denied:
            answer = None
        with timing.locked(s.lock):
            if not snapshot.owns(s):
                return False
            with s.joined():
                if answer is None:
                    _defer(s, snapshot)
                    return False
                try:
                    _settle(s, answer)
                except Denied as error:
                    if error.code not in ("review_evidence_stale", "review_source_unverified"):
                        raise
                    _defer(s, snapshot)
                    return False
            return True
    except (Denied, KeyError, ValueError, TypeError):
        # In particular, a changed authorization, epoch, binding or pin discards the answer.
        return False
    finally:
        with timing.locked(s.lock):
            if index.generation == snapshot.generation:
                index.refreshing.discard((snapshot.run["id"], snapshot.team))


@contextmanager
def poll(s: "WorkflowRuntime") -> Iterator[Timing]:
    """Only scheduling queries count here. SQL timings of graph execution are independent."""
    index = schedule(s.store)
    before, timing = index.queries, Timing()
    try:
        yield timing
    finally:
        s.telemetry._emit("generic_poll", queries=index.queries - before, **timing.fields())


def sample_queue(s: "WorkflowRuntime") -> None:
    now = datetime.fromisoformat(s.clock())
    queued, running, held, oldest, started, since = schedule(s.store).queue()

    def age(value: str | None, clock: datetime) -> int:
        return max(0, int((clock - datetime.fromisoformat(value)).total_seconds())) if value else 0

    queue_age, running_age, source_age = (
        age(oldest, now),
        age(started, now),
        age(since, s.hold_clock()),
    )
    s.telemetry.writer(s.store.lease.held)
    s.telemetry.queue(queued)
    s.telemetry._emit(
        "generic_queue",
        queued=queued,
        running=running,
        waiting_for_source=held,
        rollbacks=schedule(s.store).rollbacks,
        queue_age_seconds=queue_age,
        running_age_seconds=running_age,
        source_wait_seconds=source_age,
        run_stuck=max(queue_age, running_age) > 900,
        source_stuck=source_age > 3600,
    )
