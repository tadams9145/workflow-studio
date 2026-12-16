"""Per-caller admission and API limits shared by Studio's request entry points."""

from collections import OrderedDict, deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from .contracts import Denied
from .interfaces.access import Caller
from .interfaces.limits import LIMITS, read_limits

Identity = tuple[str, str]


class Window:
    def __init__(self, capacity: int, seconds: int, clock: Callable[[], float]) -> None:
        self.capacity = capacity
        self.seconds = seconds
        self.clock = clock
        self.lock = Lock()
        self.callers: OrderedDict[Identity, deque[tuple[float, int]]] = OrderedDict()

    def take(self, identity: Identity, cost: int) -> bool:
        with self.lock:
            now = self.clock()
            cutoff = now - self.seconds
            while self.callers:
                first = next(iter(self.callers))
                if self.callers[first][-1][0] > cutoff:
                    break
                self.callers.popitem(last=False)
            events = self.callers.get(identity, deque())
            while events and events[0][0] <= cutoff:
                events.popleft()
            if sum(cost for _, cost in events) + cost > self.capacity:
                return False
            events.append((now, cost))
            self.callers[identity] = events
            self.callers.move_to_end(identity)
            return True


class ApiLimits:
    def __init__(
        self, environ: Mapping[str, str], *, clock: Callable[[], float] = monotonic
    ) -> None:
        self.values = read_limits(environ, "api")
        self.windows = {
            name: Window(self.values[name], seconds, clock)
            for name, seconds in (
                ("api_calls_per_minute", 60),
                ("person_requests_per_hour", 3600),
                ("application_requests_per_hour", 3600),
                ("case_runs_per_hour", 3600),
            )
        }

    def _take(self, name: str, caller: Caller, message: str, cost: int = 1) -> None:
        kind = (
            "application" if caller.kind in ("application", "rehearsal_application") else "person"
        )
        if cost and not self.windows[name].take((kind, caller.object_id), cost):
            raise Denied(LIMITS[name].code, message, 429)

    def api_call(self, caller: Caller) -> None:
        self._take("api_calls_per_minute", caller, "Too many API calls. Try again in a minute.")

    def admit(self, caller: Caller) -> None:
        if caller.kind in ("application", "rehearsal_application"):
            self._take(
                "application_requests_per_hour",
                caller,
                "This calling application reached its hourly request limit.",
            )
        elif caller.kind == "person":
            self._take("person_requests_per_hour", caller, "You reached your hourly request limit.")

    def case_runs(self, caller: Caller, count: int) -> None:
        if caller.kind == "person":
            self._take(
                "case_runs_per_hour", caller, "You reached your hourly case run limit.", count
            )


@dataclass
class RequestBudget:
    limits: ApiLimits
    caller: Caller
    charged: bool = False


_current: ContextVar[RequestBudget | None] = ContextVar("studio_request_budget", default=None)


@contextmanager
def request_budget(limits: ApiLimits, caller: Caller | None) -> Iterator[None]:
    budget = RequestBudget(limits, caller) if caller is not None else None
    token = _current.set(budget)
    try:
        if budget is not None:
            limits.api_call(budget.caller)
        yield
    finally:
        _current.reset(token)


def charge_admission() -> None:
    budget = _current.get()
    if budget is not None and not budget.charged:
        budget.limits.admit(budget.caller)
        budget.charged = True


def charge_case_runs(count: int) -> None:
    budget = _current.get()
    if budget is not None:
        budget.limits.case_runs(budget.caller, count)


def check_queue(queued: int, capacity: int) -> None:
    if queued >= capacity:
        raise Denied(LIMITS["queued_runs"].code, "The worker queue reached its run limit.", 409)
