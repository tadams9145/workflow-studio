"""One leased writer with separate, bounded pricing and generic turns."""

import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from time import monotonic
from typing import TYPE_CHECKING, Any

from . import due_work
from .health import WorkerWatch, worker_stop
from .pricing_v2 import admission, recovery, scheduling

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

LEASE_SECONDS = 1.0
HOUSEKEEPING_SECONDS = 60.0
DRAIN_SECONDS = 5.0
# Includes the broker's per-operation deadlines and immediate retries.
MAX_JOB_SECONDS = 25 * 60.0
Housekeeping = Callable[[], bool | None]


def _join(thread: threading.Thread | None, deadline: float) -> None:
    if thread is not None:
        thread.join(timeout=max(0.0, deadline - monotonic()))


class PricingSlot:
    """One pricing turn. Its cancellation event belongs to that turn for its entire life."""

    def __init__(self, wake: threading.Event) -> None:
        self.wake = wake
        self.cancelled = threading.Event()
        self.execution: scheduling.Execution | None = None
        self._thread: threading.Thread | None = None
        self._failure: BaseException | None = None
        self._renew = 0.0
        self._stop = 0.0
        self.timed_out = False
        self._stopped = False

    def available(self, now: float) -> bool:
        if self._thread is not None:
            if self._thread.is_alive():
                execution = self.execution
                if now >= self._stop:
                    # Never renew or count another failure for a fenced provider call.
                    self.cancelled.set()
                    self.timed_out = True
                elif now >= self._renew and execution is not None:
                    execution.renew()
                    self._renew = now + HOUSEKEEPING_SECONDS
                return False
            self._thread.join()
            self._thread = None
            failure, self._failure = self._failure, None
            if self.timed_out and not self._stopped:
                self.timed_out = False
                self.cancelled = threading.Event()
            elif failure is not None and not self.cancelled.is_set():
                raise RuntimeError("Pricing work was interrupted.") from failure
        return not self.cancelled.is_set()

    def start(self, now: float, run: Callable[[], None]) -> None:
        def work() -> None:
            worker_stop.set(self.cancelled)
            try:
                if not self.cancelled.is_set():
                    run()
            except BaseException as error:
                self._failure = error
            finally:
                self.wake.set()

        self._renew = now + HOUSEKEEPING_SECONDS
        self._stop = now + MAX_JOB_SECONDS
        self._thread = threading.Thread(target=work, name="workflow-studio-pricing", daemon=True)
        try:
            self._thread.start()
        except RuntimeError:
            self._thread = None
            raise

    def stop(self, *, deadline: float | None = None) -> None:
        self._stopped = True
        self.cancelled.set()
        _join(self._thread, deadline if deadline is not None else monotonic() + DRAIN_SECONDS)


class _GenericSlot:
    """Run a single requested generic turn at a time, off the supervisor's timer loop."""

    def __init__(
        self, work: Callable[[], bool], wake: threading.Event, stopping: threading.Event
    ) -> None:
        self._work = work
        self._wake = wake
        self._stopping = stopping
        self._request = threading.Event()
        self.busy = threading.Event()
        self._thread: threading.Thread | None = None
        self._failure: BaseException | None = None

    def _run(self) -> None:
        worker_stop.set(self._stopping)
        while True:
            self._request.wait()
            self._request.clear()
            if self._stopping.is_set():
                return
            try:
                more = self._work()
            except BaseException as error:
                self._failure = error
                self.busy.clear()
                self._wake.set()
                return
            self.busy.clear()
            # An idle turn must not wake itself and defeat the five-second backoff.
            if more:
                self._wake.set()

    def request(self) -> None:
        if self.busy.is_set() or self._stopping.is_set():
            return
        if self._failure is not None:
            failure, self._failure = self._failure, None
            self._thread = None
            raise RuntimeError("Generic work was interrupted.") from failure
        if self._thread is None:
            thread = threading.Thread(target=self._run, name="workflow-studio-generic", daemon=True)
            thread.start()
            self._thread = thread
        self.busy.set()
        self._request.set()

    def stop(self, deadline: float) -> None:
        self._stopping.set()
        self._request.set()
        _join(self._thread, deadline)


class Writer:
    """A standby only seeks the lease. Only the writer recovers, claims and renews."""

    def __init__(
        self,
        service: "WorkflowRuntime",
        *,
        clock: Callable[[], float] = monotonic,
        housekeeping: Housekeeping | None = None,
        watch: WorkerWatch | None = None,
    ) -> None:
        self._service = service
        self._clock = clock
        self._store: Any = getattr(service, "store", None)
        self._acquire: Callable[[], bool] | None = getattr(self._store, "acquire_lease", None)
        self._next_ask = 0.0
        self._housekeeping = housekeeping
        self._next_housekeeping = 0.0
        self._next_expiry = 0.0
        self._backfill = True
        self._watch = watch
        self.stopping = threading.Event()
        self.wake = getattr(service, "work_wake", None) or threading.Event()
        self.pricing = PricingSlot(self.wake)
        self._retiring: PricingSlot | None = None
        self._generic = _GenericSlot(service.work_next, self.wake, self.stopping)
        # A server with pricing routes can have accepted requests from a previous
        # deployment even while the optional source adapter is absent.
        self._pricing_routes = hasattr(service, "pricing_worker")
        self._pricing: admission.PricingAdmitter | None = getattr(service, "pricing_worker", None)
        self._attach(service)

    def _attach(self, service: Any) -> None:
        # HTTP execution has no worker_stop context. Keep this event set on detach
        # so the old writer cannot accept late replies while its replacement starts.
        service._writer_stopping = self.stopping
        service.worker_wake = self.wake
        service.pricing_slot = self.pricing

    def _detach(self, service: Any) -> None:
        if getattr(service, "pricing_slot", None) is self.pricing:
            service.pricing_slot = None
            service.worker_wake = None

    def _pricing_available(self, now: float) -> bool:
        # A Python thread blocked in provider I/O cannot be killed. Retain at most one
        # cancelled thread while a replacement proceeds under a different fence. The
        # old claim remains charged and becomes due on its original lease timer.
        if self._retiring is not None and self._retiring.available(now):
            self._retiring = None
        previously_expired = self.pricing.timed_out
        available = self.pricing.available(now)
        if self.pricing.timed_out:
            if not previously_expired:
                self._service.telemetry._emit("pricing_timeout", count=1)
            if self._retiring is None and not self.stopping.is_set():
                self._retiring = self.pricing
                self.pricing = PricingSlot(self.wake)
                self._attach(self._service)
                available = True
        if self._watch is not None:
            self._watch.saturated(self.pricing.timed_out)
        return available

    def _deadlines(self, now: float) -> bool:
        if now < self._next_expiry:
            return False
        self._next_expiry = now + HOUSEKEEPING_SECONDS
        more = self._pricing_routes and recovery.expire(self._service) == recovery.BATCH
        if self._generic.busy.is_set():
            # The ordinary turn owns its sweeps when idle. Keep draining overdue
            # reviews and source holds even if that turn is waiting for remote I/O.
            with self._service.lock:
                if not self.stopping.is_set() and self._service.store.lease.held:
                    more = due_work.deadlines(self._service) or more
                    self._service._sample_queue()
        if more:
            self._next_expiry = now
        return more

    def _step(self, *, supervised: bool) -> bool:
        if self.stopping.is_set():
            return False
        now = self._clock()
        if self._store is not None and not self._store.lease.held:
            if self._acquire is None or now < self._next_ask:
                return False
            self._next_ask = now + LEASE_SECONDS
            if not self._acquire() or self.stopping.is_set():
                return False
            self._service.recover_worker()
            self._backfill = True
        pricing = self._pricing
        available = pricing is not None and self._pricing_available(now)
        more = False
        if self._pricing_routes and self._backfill and not self.stopping.is_set():
            self._backfill = recovery.backfill(self._service)
            self._next_expiry = now
            more = self._backfill
        more = self._deadlines(now) or more
        if pricing is not None and available and not self.stopping.is_set():
            if due := scheduling.due(self._service):
                team, key = due[0]

                def dispatch() -> None:
                    if not self.stopping.is_set():
                        admission.process_job(self._service, team, key, pricing)

                self.pricing.start(now, dispatch)
                more = True
        if self.stopping.is_set():
            return False
        if self._housekeeping is not None and now >= self._next_housekeeping:
            self._next_housekeeping = now + HOUSEKEEPING_SECONDS
            if self._housekeeping():
                self._next_housekeeping = now
                more = True
        if self.stopping.is_set():
            return False
        if supervised:
            self._generic.request()
            return more
        return bool(self._service.work_next()) or more

    def step(self) -> bool:
        """An explicit in-process turn waits for its generic result."""
        token = worker_stop.set(self.stopping)
        try:
            return self._step(supervised=False)
        finally:
            worker_stop.reset(token)

    def supervised_step(self) -> bool:
        return self._step(supervised=True)

    def recover(self) -> None:
        # A different operation may have failed while a generic reply was in flight.
        # Recovery must not classify that live turn as interrupted.
        if not self._generic.busy.is_set():
            self._service.recover_worker()

    def stop(self) -> None:
        self.stopping.set()
        self.pricing.cancelled.set()
        self.wake.set()

    def release(self, *, deadline: float | None = None) -> None:
        self.stop()
        if deadline is None:
            deadline = monotonic() + DRAIN_SECONDS
        self._generic.stop(deadline)
        self.pricing.stop(deadline=deadline)
        if self._retiring is not None:
            self._retiring.stop(deadline=deadline)
        self._detach(self._service)
        release = getattr(self._store, "release_lease", None)
        if release is not None:
            release()


@contextmanager
def supervised_worker(
    service: "WorkflowRuntime", watch: WorkerWatch, housekeeping: Housekeeping | None = None
) -> Iterator[None]:
    """One lifecycle for the loopback server and the hosted application."""
    writer = Writer(service, housekeeping=housekeeping, watch=watch)
    thread = threading.Thread(
        target=watch.supervise,
        args=(
            writer.stopping,
            writer.supervised_step,
            writer.recover,
            writer.wake,
            lambda: not service.store.lease.held,
        ),
        name="workflow-studio-worker",
        daemon=True,
    )
    thread.start()
    try:
        yield
    finally:
        deadline = monotonic() + DRAIN_SECONDS
        writer.stop()
        _join(thread, deadline)
        writer.release(deadline=deadline)


def worker_lifespan(
    service: "WorkflowRuntime", watch: WorkerWatch, housekeeping: Housekeeping | None = None
) -> Callable[[Any], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(_app: Any) -> AsyncIterator[None]:
        with supervised_worker(service, watch, housekeeping):
            yield

    return lifespan
