"""Bounded recovery of pre-scheduler pricing documents and due deadlines."""

from typing import Any
from uuid import uuid4

from .. import recording
from ..contracts import digest
from ..store.pricing_jobs import seek
from . import admission, scheduling

PROGRESS = ("pricing_v2_backfill", "job_tickets", "_store")
BATCH = 20


def backfill(s: Any, limit: int = BATCH) -> bool:
    """Index one page from a signed cursor, never rewriting the original record.

    The new writer creates jobs in the original transaction. A row inserted
    behind this cursor therefore cannot be missed. Do not downgrade to a writer
    that does not know about tickets once this pass has started.
    """
    with s.lock, s.store.write():
        if not s.store.lease.held:
            return False
        progress = s.get(*PROGRESS, required=False) or {"kind": admission.PENDING}
        kind = progress["kind"]
        if not kind:
            return False
        page = seek(s.store, kind, after=progress.get("after"), limit=limit)
        task = uuid4().hex
        changed: dict[str, int] = {}
        for key, team in page:
            # A legacy claim has no ticket and may still name a live epoch.
            name = f"admission:{key}" if kind == admission.PENDING else f"expire:{key}"
            job = s.get(scheduling.JOBS, name, team, required=False)
            if job is not None and job.get("ticket"):
                continue
            row = s.get(kind, key, team)
            if kind == admission.PENDING:
                if row.get("state") != "being_admitted":
                    continue
            elif not (admission._retryable(row) or row["status"] == "in_review"):
                continue
            if team not in changed:
                recording.change(
                    s,
                    team,
                    "studio",
                    "start_upgrade",
                    "pricing_v2_backfill",
                    task,
                    digest([kind, task]),
                    actor_kind="system",
                )
                changed[team] = 0
            if kind == admission.PENDING:
                admission._schedule_admission(s, team, row, legacy=True)
            else:
                admission._schedule_run(s, team, row, legacy=True)
            changed[team] += 1
        for team, count in changed.items():
            recording.change(
                s,
                team,
                "studio",
                "end_upgrade",
                "pricing_v2_backfill",
                task,
                digest([kind, task, count]),
                actor_kind="system",
            )
        if len(page) == limit:
            progress = {"kind": kind, "after": list(page[-1])}
        else:
            progress = {"kind": admission.RUNS if kind == admission.PENDING else None}
        s.put(*PROGRESS, progress)
        return bool(progress["kind"])


def expire(s: Any, limit: int = BATCH) -> int:
    """Process one indexed page, including deadlines while another claim is in flight."""
    count = 0
    for team, key in scheduling.due(s, limit=limit, deadlines=True):
        with s.lock, s.store.write():
            timer = s.get(scheduling.JOBS, key, team, required=False)
            if (
                not timer
                or not timer.get("ticket")
                or scheduling.instant(timer["not_before"]) > scheduling.now(s)
            ):
                continue
            identity = key.removeprefix("expire:")
            if identity.startswith("admission:"):
                ref = identity.removeprefix("admission:")
                pending = s.get(admission.PENDING, ref, team, required=False)
                if pending and pending["state"] == "being_admitted":
                    s.put(
                        admission.PENDING,
                        ref,
                        team,
                        {
                            **pending,
                            "state": "refused",
                            "closed": {"at": s.clock(), "reason": "source_wait_expired"},
                        },
                    )
                    count += 1
                scheduling.finish(s, team, identity)
                scheduling.finish(s, team, key)
                continue
            run = s.get(admission.RUNS, identity, team, required=False)
            if run is None or run["status"] in admission.TERMINAL:
                admission._finish_run(s, team, identity)
                continue
            due = admission._deadline(s, run)
            job = s.get(scheduling.JOBS, f"held:{identity}", team, required=False) or {}
            if not job.get("ticket"):
                job = s.get(scheduling.JOBS, f"refresh:{identity}", team, required=False) or {}
            if admission._close_due(
                s, team, run, job if job.get("ticket") else {"deadline": due.isoformat()}
            ):
                count += 1
            else:
                scheduling.finish(s, team, key)
                scheduling.enqueue(s, team, key, due)
    return count
