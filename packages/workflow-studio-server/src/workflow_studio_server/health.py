"""Content-free probes and supervision for the foreground worker."""

from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Event, Lock, RLock
from time import monotonic

from .telemetry import Telemetry

_WORKER_HEARTBEAT_SECONDS = 30
_RESTART_WINDOW_SECONDS = 600
_STOP_LIMIT = 3

# Each turn keeps its original fence even if a replacement writer attaches to the same
# service. Other contexts (HTTP readers and explicit, in-process runs) have no stop signal.
worker_stop: ContextVar[Event | None] = ContextVar("worker_stop", default=None)


def worker_stopping() -> bool:
    signal = worker_stop.get()
    return signal is not None and signal.is_set()


@dataclass(frozen=True)
class StoreHealth:
    schema: int | None
    supported: bool
    writer: bool | None


@dataclass(frozen=True)
class Detail:
    live: bool
    ready: bool
    writer: bool | None
    schema: int | None


class IdleWait:
    """A commit can interrupt even the longest idle wait. The store remains authoritative."""

    def __init__(self, wake: Event, telemetry: Telemetry | None = None) -> None:
        self.wake = wake
        self.telemetry = telemetry
        self.delay = 0.2

    def reset(self) -> None:
        self.delay = 0.2

    def wait(self, *, standby: bool = False, stopping: Event | None = None) -> None:
        before = monotonic()
        signalled = self.wake.wait(1.0 if standby else self.delay)
        if self.telemetry is not None:
            self.telemetry._emit(
                "generic_wait",
                standby=standby,
                signalled=signalled,
                duration_ms=round(1000 * (monotonic() - before), 3),
            )
        if signalled:
            if self.wake is not stopping:
                self.wake.clear()
            self.reset()
        elif not standby:
            self.delay = min(5.0, self.delay * 2)


class Timing:
    """Measure wall time and lock ownership separately, without retaining any identifiers."""

    def __init__(self) -> None:
        self.started = monotonic()
        self.lock_seconds = 0.0

    @contextmanager
    def locked(self, lock: RLock) -> Iterator[None]:
        with lock:
            began = monotonic()
            try:
                yield
            finally:
                self.lock_seconds += monotonic() - began

    def fields(self) -> dict[str, float]:
        return {
            "duration_ms": round(1000 * (monotonic() - self.started), 3),
            "lock_ms": round(1000 * self.lock_seconds, 3),
        }


class WorkerWatch:
    def __init__(self, telemetry: Telemetry, *, clock: Callable[[], float] = monotonic) -> None:
        self._telemetry = telemetry
        self._clock = clock
        self._lock = Lock()
        self._heartbeat: float | None = None
        self._stops: deque[float] = deque()
        self._tripped = False
        self._saturated = False

    def saturated(self, blocked: bool) -> None:
        """Two stalled pricing calls prevent dispatch. The supervisor still services timers."""
        with self._lock:
            self._saturated = blocked

    def report(self) -> None:
        with self._lock:
            self._heartbeat = self._clock()

    def state(self) -> tuple[bool, bool]:
        with self._lock:
            fresh = (
                not self._saturated
                and self._heartbeat is not None
                and self._clock() - self._heartbeat <= _WORKER_HEARTBEAT_SECONDS
            )
            return not self._tripped, fresh

    def _stopped(self) -> bool:
        with self._lock:
            now = self._clock()
            while self._stops and now - self._stops[0] > _RESTART_WINDOW_SECONDS:
                self._stops.popleft()
            self._stops.append(now)
            self._heartbeat = None
            self._tripped = len(self._stops) >= _STOP_LIMIT
            return self._tripped

    def supervise(
        self,
        stopping: Event,
        work: Callable[[], bool],
        recover: Callable[[], None],
        wake: Event | None = None,
        standby: Callable[[], bool] = lambda: False,
    ) -> None:
        idle = IdleWait(wake if wake is not None else stopping, self._telemetry)
        restarting = False
        token = worker_stop.set(stopping)
        try:
            while not stopping.is_set():
                try:
                    if restarting:
                        self._telemetry.worker_restart()
                        recover()
                        restarting = False
                    self.report()
                    if work():
                        idle.reset()
                    elif not stopping.is_set():
                        idle.wait(standby=standby(), stopping=stopping)
                except Exception:
                    if stopping.is_set():
                        return
                    self._telemetry.worker_stop()
                    if self._stopped():
                        return
                    restarting = True
                    stopping.wait(0.2)
        finally:
            worker_stop.reset(token)
            if not stopping.is_set():
                with self._lock:
                    self._tripped = True
                    self._heartbeat = None


class Health:
    def __init__(
        self, store: Callable[[], StoreHealth], worker: WorkerWatch, telemetry: Telemetry
    ) -> None:
        self._store = store
        self._worker = worker
        self._telemetry = telemetry

    def live(self) -> bool:
        return self._worker.state()[0]

    def details(self) -> Detail:
        began = monotonic()
        store = self._store()
        if store.writer is not None:
            self._telemetry.writer(store.writer)
        live, fresh = self._worker.state()
        ready = (
            live and store.supported and (store.writer is False or (store.writer is True and fresh))
        )
        self._telemetry._emit(
            "generic_readiness",
            ready=ready,
            duration_ms=round((monotonic() - began) * 1000, 3),
        )
        return Detail(live, ready, store.writer, store.schema)
