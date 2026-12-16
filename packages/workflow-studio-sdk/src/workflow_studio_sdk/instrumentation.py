"""Opt-in, failure-isolated operational telemetry with no implicit exporter."""

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict, get_args

from .event_models import RunStatus

Operation = Literal["submit_run", "get_run", "get_run_events", "get_evidence"]
Status = Literal["ok", "error"] | RunStatus
_OPERATIONS = frozenset(get_args(Operation))
_STATUSES = frozenset(("ok", "error", *get_args(RunStatus)))


@dataclass(frozen=True, slots=True)
class InstrumentationEvent:
    operation: Operation
    status: Status
    duration_ms: float
    run_id: str | None = None
    release_id: str | None = None
    step_id: str | None = None


Instrumentation = Callable[[InstrumentationEvent], None]


class _TraceFields(TypedDict, total=False):
    run_id: str
    release_id: str
    step_id: str
    status: Status


class _Span(Protocol):
    def end(self, end_time: int | None = None) -> None: ...


class _Tracer(Protocol):
    def start_span(
        self, name: str, *, attributes: Mapping[str, str | float], start_time: int
    ) -> _Span: ...


def _safe_id(value: str | None, pattern: str) -> str | None:
    return value if type(value) is str and re.fullmatch(pattern, value) else None


def _emit(
    hook: Instrumentation,
    operation: Operation,
    start: float,
    fields: _TraceFields,
) -> None:
    hook(
        InstrumentationEvent(
            operation=operation,
            status=fields.get("status", "ok"),
            duration_ms=min(300_000.0, max(0.0, (time.monotonic() - start) * 1000)),
            run_id=_safe_id(fields.get("run_id"), r"run_[a-f0-9]{24}"),
            release_id=_safe_id(fields.get("release_id"), r"rel_[a-f0-9]{24}"),
            step_id=_safe_id(fields.get("step_id"), r"[a-z][a-z0-9_.-]{0,63}"),
        )
    )


def _measure[Result](
    hook: Instrumentation | None,
    operation: Operation,
    action: Callable[[], Result],
    known: _TraceFields,
    describe: Callable[[Result], _TraceFields],
) -> Result:
    if hook is None:
        return action()
    start = time.monotonic()
    try:
        value = action()
    except Exception:
        try:
            _emit(hook, operation, start, {**known, "status": "error"})
        except BaseException:
            pass
        raise
    try:
        _emit(hook, operation, start, {**known, **describe(value)})
    except BaseException:
        pass
    return value


def create_opentelemetry_instrumentation(tracer: _Tracer) -> Instrumentation:
    """Adapt an existing caller-owned tracer without importing or configuring OpenTelemetry."""

    def record(event: InstrumentationEvent) -> None:
        if (
            type(event) is not InstrumentationEvent
            or type(event.operation) is not str
            or event.operation not in _OPERATIONS
            or type(event.status) is not str
            or event.status not in _STATUSES
            or type(event.duration_ms) not in (int, float)
            or not 0 <= event.duration_ms <= 300_000
        ):
            return
        attributes: dict[str, str | float] = {
            "workflow_studio.status": event.status,
            "workflow_studio.duration_ms": event.duration_ms,
        }
        for key, value, pattern in (
            ("workflow_studio.run_id", event.run_id, r"run_[a-f0-9]{24}"),
            ("workflow_studio.release_id", event.release_id, r"rel_[a-f0-9]{24}"),
            ("workflow_studio.step_id", event.step_id, r"[a-z][a-z0-9_.-]{0,63}"),
        ):
            safe = _safe_id(value, pattern)
            if safe is not None:
                attributes[key] = safe
        try:
            end = time.time_ns()
            span = tracer.start_span(
                f"workflow_studio.{event.operation}",
                attributes=attributes,
                start_time=end - round(event.duration_ms * 1_000_000),
            )
            span.end(end_time=end)
        except BaseException:
            pass

    return record
