"""Signed pricing jobs, due tickets, private reservations and admission capacity.

Only the writer moves tickets. Every move and the state it represents share one
transaction. A ticket points at the next *effective* due time, including claim
expiry. Recovering a stopped worker therefore requires no scan of running jobs.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any

from .. import api_limits
from ..contracts import Denied, digest
from ..health import worker_stop, worker_stopping
from ..interfaces.broker import BrokerAnswer, BrokerCall, BrokerClient
from ..interfaces.limits import LIMITS
from ..store.pricing_jobs import seek

JOBS = "pricing_v2_work_claim"
DUE = "pricing_v2_due"
DEADLINES = "pricing_v2_deadline"
RESERVATIONS = "pricing_v2_reservation"
QUOTA = "admission_hour"
CAPACITY = ("pricing_v2_queue", "slots", "_store")
CLAIM_SECONDS = 300
IN_PROGRESS = "admission_in_progress"


def instant(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


def now(s: Any) -> datetime:
    return instant(s.clock())


def wake(s: Any) -> None:
    signal = getattr(s, "worker_wake", None)
    if signal is not None:
        signal.set()


def queued(s: Any) -> int:
    return int((s.get(*CAPACITY, required=False) or {}).get("count", 0))


def charge(s: Any, *, check_only: bool = False) -> str:
    """One rolling window per verified caller, in the same commit as the new key.

    A direct internal call need not have an HTTP request budget. The queue
    capacity still applies. Generic and pricing HTTP submissions share this hook.
    """
    budget = api_limits._current.get()
    if budget is None:
        return "person"
    caller = budget.caller
    if caller.kind == "system" or budget.charged:
        return caller.kind
    kind = "person" if caller.kind == "person" else "application"
    name = f"{kind}_requests_per_hour"
    key = digest([kind, caller.object_id])
    usage = s.get(QUOTA, key, "_store", required=False) or {}
    clock = now(s)
    cutoff = clock - timedelta(hours=1)
    charges = [value for value in usage.get("events", []) if instant(value) > cutoff]
    if len(charges) >= budget.limits.values[name]:
        raise Denied(LIMITS[name].code, "The caller reached its hourly request limit.", 429)
    if not check_only:
        s.put(QUOTA, key, "_store", {"events": [*charges, clock.isoformat()]})
    return caller.kind


def _slot(s: Any, delta: int) -> int:
    usage = s.get(*CAPACITY, required=False) or {}
    count = usage.get("count", 0) + delta
    if count < 0:
        raise Denied("integrity_failed", "The pricing queue failed verification.", 409)
    sequence = int(usage.get("sequence", 0)) + int(delta > 0)
    s.put(*CAPACITY, {"count": count, "sequence": sequence})
    return sequence


def _ticket_kind(key: str) -> str:
    return DEADLINES if key.startswith("expire:") else DUE


def _prefix(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%d%H%M%S%f")


def _move(s: Any, team: str, key: str, job: dict[str, Any], due: datetime) -> None:
    kind = _ticket_kind(key)
    ticket = f"{_prefix(due)}-{job.get('sequence', 0):020d}-{key}"
    with s.store.write() as tx:
        if job.get("ticket") != ticket:
            if job.get("ticket"):
                tx.delete(kind, job["ticket"], team)
            tx.insert(kind, ticket, team, {"job": key})
        s.put(JOBS, key, team, {**job, "ticket": ticket, "not_before": due.isoformat()})


def enqueue(s: Any, team: str, key: str, due: datetime, **metadata: Any) -> bool:
    """Attach one ticket. Repeated requests never reset backoff, deadlines or ownership."""
    with s.lock, s.store.write():
        job = s.get(JOBS, key, team, required=False) or {}
        if job.get("ticket"):
            return False
        if key.startswith("admission:"):
            metadata["sequence"] = _slot(s, 1)
        until = job.get("until")
        if until:
            due = max(due, instant(until))  # preserve a legacy worker's claim
        _move(s, team, key, {**metadata, "epoch": job.get("epoch", 0), "until": until}, due)
        return True


def rebind_refresh(s: Any, team: str, run_id: str, reader: str) -> None:
    """Replace a revoked reader inside the caller's authorization transaction.

    A claimed job's due time is only its lease timeout. Fence the old worker and
    make it due now. An unclaimed job keeps its original backoff and ticket.
    """
    key = f"refresh:{run_id}"
    job = s.get(JOBS, key, team)
    if job.get("until"):
        job.update(reader=reader, epoch=job["epoch"] + 1, until=None)
        _move(s, team, key, job, now(s))
    else:
        s.put(JOBS, key, team, {**job, "reader": reader})


def finish(s: Any, team: str, key: str, *, published: bool = False) -> None:
    """Keep the epoch as an ABA fence if this run needs another refresh."""
    with s.store.write() as tx:
        job = s.get(JOBS, key, team, required=False)
        if job is None or not job.get("ticket"):
            return
        tx.delete(_ticket_kind(key), job["ticket"], team)
        settled = {"epoch": job["epoch"], "until": None}
        if key.startswith("refresh:"):
            from .operations import close_generation

            # Expiry and revocation must discard even uncommitted private output.
            close_generation(s, team, job["run_id"])
        if key.startswith("admission:"):
            if not published:
                from .operations import discard_unpublished

                settled["usage"] = discard_unpublished(s, team, job["run_id"])
            _slot(s, -1)
            if record := job.get("reservation"):
                held = s.get(RESERVATIONS, record, team, required=False)
                if held is not None and held["job"] == key:
                    tx.delete(RESERVATIONS, record, team)
        s.put(JOBS, key, team, settled)


def due(
    s: Any, *, team: str | None = None, limit: int = 1, deadlines: bool = False
) -> list[tuple[str, str]]:
    kind = DEADLINES if deadlines else DUE
    ready: list[tuple[str, str]] = []
    with s.lock:
        # The next microsecond is an exclusive bound, including all ties at now.
        end = _prefix(now(s) + timedelta(microseconds=1))
        for ticket, owner in seek(s.store, kind, before=end, team=team, limit=limit):
            key = s.get(kind, ticket, owner)["job"]
            job = s.get(JOBS, key, owner)
            if job.get("ticket") != ticket or _ticket_kind(key) != kind:
                raise Denied("integrity_failed", "A pricing ticket failed verification.", 409)
            ready.append((owner, key))
    return ready


def claim(s: Any, team: str, key: str, ready: Callable[[], bool]) -> int | None:
    with s.lock, s.store.write():
        if worker_stopping() or not s.store.lease.held or not ready():
            return None
        job = s.get(JOBS, key, team, required=False)
        if job is None or not job.get("ticket"):
            return None
        moment = now(s)
        if instant(job["not_before"]) > moment or (
            job.get("until") and instant(job["until"]) > moment
        ):
            return None
        if s.get(_ticket_kind(key), job["ticket"], team)["job"] != key:
            raise Denied("integrity_failed", "A pricing ticket failed verification.", 409)
        epoch = int(job["epoch"]) + 1
        until = moment + timedelta(seconds=CLAIM_SECONDS)
        _move(s, team, key, {**job, "epoch": epoch, "until": until.isoformat()}, until)
        return epoch


def _owned(s: Any, team: str, key: str, epoch: int) -> dict[str, Any] | None:
    if getattr(s, "closed", False) or not s.store.lease.held:
        return None
    owner = current.get()
    if owner is not None and owner.cancelled.is_set():
        return None
    held: dict[str, Any] = s.get(JOBS, key, team, required=False) or {}
    if held.get("epoch") == epoch and held.get("until") and instant(held["until"]) > now(s):
        return held
    return None


def owns(s: Any, team: str, key: str, epoch: int) -> bool:
    return _owned(s, team, key, epoch) is not None


def busy() -> Denied:
    return Denied(IN_PROGRESS, "This request is waiting for its worker.", 409)


def require(s: Any, team: str, key: str, epoch: int) -> dict[str, Any]:
    held = _owned(s, team, key, epoch)
    if held is None:
        raise busy()
    return held


def defer(s: Any, team: str, key: str, epoch: int, until: datetime, **metadata: Any) -> None:
    with s.lock, s.store.write():
        job = require(s, team, key, epoch)
        _move(s, team, key, {**job, **metadata, "until": None}, until)


def release(s: Any, team: str, key: str, epoch: int) -> None:
    """Unexpected interruption. A dead process leaves its original lease timer instead."""
    with s.lock:
        if owns(s, team, key, epoch):
            defer(s, team, key, epoch, now(s))


@dataclass(frozen=True)
class Execution:
    """The ledger can bind each pre-dispatch intent and receipt to this current claim."""

    service: Any
    team: str
    key: str
    epoch: int
    cancelled: Event

    def verify(self) -> dict[str, Any]:
        """Call inside the same writer transaction as the intent or receipt."""
        if self.cancelled.is_set():
            raise busy()
        return require(self.service, self.team, self.key, self.epoch)

    def check_dispatch(self) -> None:
        with self.service.lock:
            job = self.verify()
            if now(self.service) >= instant(job["deadline"]):
                raise busy()

    def renew(self) -> bool:
        s = self.service
        with s.lock:
            if self.cancelled.is_set() or not owns(s, self.team, self.key, self.epoch):
                return False
            with s.store.write():
                job = self.verify()
                until = now(s) + timedelta(seconds=CLAIM_SECONDS)
                _move(s, self.team, self.key, {**job, "until": until.isoformat()}, until)
            return True


class LeasedBroker:
    """Stop further dispatches as soon as a lease lapses or shutdown fences this work."""

    def __init__(self, broker: BrokerClient, execution: Execution) -> None:
        self.broker = broker
        self.execution = execution
        self.mark = getattr(broker, "mark", None)

    def invoke(self, call: BrokerCall) -> BrokerAnswer:
        self.execution.check_dispatch()
        answer = self.broker.invoke(call)
        self.execution.check_dispatch()
        return answer


current: ContextVar[Execution | None] = ContextVar("pricing_execution", default=None)


@contextmanager
def executing(s: Any, team: str, key: str, epoch: int) -> Iterator[Execution]:
    slot = getattr(s, "pricing_slot", None)
    # Do not attach a cancelled turn to a replacement slot during a takeover.
    stopped = worker_stop.get()
    if stopped is not None and slot is not None and slot.cancelled is not stopped:
        slot = None
    execution = Execution(s, team, key, epoch, stopped or (slot.cancelled if slot else Event()))
    token = current.set(execution)
    if slot is not None:
        slot.execution = execution
    try:
        yield execution
    finally:
        current.reset(token)
        if slot is not None and slot.execution is execution:
            slot.execution = None
