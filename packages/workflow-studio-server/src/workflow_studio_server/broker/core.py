"""The broker, in its in-process form (``06-SPECS.md`` 4.2, 4.3 and 4.5).

The service form serves this same object behind one route. The broker holds no records and has
no access to the database: what it knows of a call is the call itself.
"""

import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from ..contracts import Operation, check_payload, digest, encoded
from ..interfaces.broker import (
    TIME_LIMITS,
    Binding,
    BrokerAnswer,
    BrokerCall,
    ModelAnswered,
    Observation,
    SourceAnswered,
    Status,
    reason_code_for,
)
from ..interfaces.limits import read_limits
from ..model_adapter import (
    AnswersFromExamples,
    BudgetedModelAdapter,
    ModelAdapter,
    Reply,
    ScriptedAdapter,
)
from . import pricing_dispatch
from .adapters import (
    FixtureSource,
    PromptTooLarge,
    SourceAdapter,
    SourceRefused,
    TimedOut,
    Unreachable,
    prompt_digest,
)
from .table import OperationTable, effect_of

Profile = str  # "development" or "production" (06-SPECS.md section 11)


def now() -> str:
    return datetime.now(UTC).isoformat()


# The shared answer. Why it is not ``ok`` is a listed code with no value in it (REASON_CODES);
# the words a person reads are chosen by ``studio`` from the code (refusals.py).
Answer = BrokerAnswer


def _named(value: object) -> bool:
    return type(value) is str and 0 < len(value) <= 120 and value.isascii() and value.isprintable()


class BrokerLog:
    """One line for every attempt: IDs, status, sizes, times and what answered. Never content."""

    def __init__(self, keep: int = 2000) -> None:
        self.lines: deque[dict[str, Any]] = deque(maxlen=keep)
        self.alerts: deque[dict[str, Any]] = deque(maxlen=keep)
        self._logger = logging.getLogger("workflow_studio_server.broker")

    def record(self, line: dict[str, Any]) -> None:
        self.lines.append(line)
        self._logger.info("broker_call", extra={"broker": line})

    def alert(self, code: str, binding: Binding | None) -> None:
        line = {"time": now(), "alert": code, "binding": _ids(binding)}
        self.alerts.append(line)
        self._logger.warning("broker_alert", extra={"broker": line})


def _ids(binding: Binding | None) -> dict[str, object] | None:
    return asdict(binding) if binding is not None else None


class RateWindow:
    """Calls in the last minute, for the per-minute limits."""

    def __init__(self, timer: Callable[[], float]) -> None:
        self._timer = timer
        self._seen: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def admit(self, kind: str, most: int) -> bool:
        with self._lock:
            moment = self._timer()
            seen = self._seen.setdefault(kind, deque())
            while seen and moment - seen[0] >= 60:
                seen.popleft()
            if len(seen) >= most:
                return False
            seen.append(moment)
            return True


class Broker:
    def __init__(
        self,
        *,
        model: ModelAdapter,
        table: OperationTable,
        sources: Mapping[str, SourceAdapter] | None = None,
        limits: Mapping[str, int] | None = None,
        profile: Profile = "development",
        clock: Callable[[], str] = now,
        timer: Callable[[], float] = time.monotonic,
        log: BrokerLog | None = None,
        contract_source: Any = None,
    ) -> None:
        if profile not in ("development", "production"):
            raise ValueError("Set BROKER_PROFILE to development or production.")
        self.model = model
        self.table = table
        self.sources: dict[str, SourceAdapter] = dict(sources or {"fixture": FixtureSource()})
        # Lane 9A's pricing source contract, as ``BROKER_SOURCE_PRICING_*`` configures it: the
        # ``http-contract`` adapter, or in development only the synthetic mock (``fixture``).
        # ``None`` when no pricing source is configured; real reads then answer ``unavailable``.
        # Case reads never use it: they are answered from the recorded examples.
        self.contract_source = contract_source
        self._contract_examples: Any = None
        self.limits = dict(limits if limits is not None else read_limits({}, "broker"))
        self.profile = profile
        self.log = log or BrokerLog()
        self._clock = clock
        self._timer = timer
        self._window = RateWindow(timer)
        self._examples = ScriptedAdapter()

    # The one route: perform one operation, if the table holds it for the call's workspace.
    def invoke(self, call: BrokerCall) -> Answer:
        started, began = self._clock(), self._timer()
        # Version 2's source reads and attachment operations, at their canonical references only.
        kind = pricing_dispatch.kind_of(call.operation)
        if kind is not None:
            answer = pricing_dispatch.perform(self, call, kind, started, began)
        else:
            operation = self.table.resolve(call.operation, call.binding.workspace)
            answer = self._perform(call, operation, started, began)
        self._record(call, answer, began)
        return answer

    def source_version(self, workspace: str, operation: Operation) -> Mapping[str, Any] | None:
        """The version and as-of time of the data a read would return now (freshness)."""
        from .table import reference

        resolved = self.table.resolve(reference(operation), workspace)
        if resolved is None:
            return None
        return self._version(workspace, resolved)

    def _version(self, workspace: str, operation: Operation) -> Mapping[str, Any] | None:
        source = self._source(operation)
        if self.profile == "production" and source.name == "fixture":
            return None
        return source.version(workspace, operation)

    def _source(self, operation: Operation) -> SourceAdapter:
        return self.sources["fixture"]

    def _perform(
        self, call: BrokerCall, operation: Operation | None, started: str, began: float
    ) -> Answer:
        if operation is None:
            return self._answer("refused", started, "operation_unknown")
        # What the call is, from the table's own operation: the table resolved it at the effect
        # its connection gives, so the call's claimed effect is checked, never trusted alone.
        effect = effect_of(operation)
        try:
            text = encoded(dict(call.inputs))
        except (ValueError, TypeError, RecursionError):
            return self._answer("refused", started, "input_invalid")
        if len(text.encode()) > self.limits["input_bytes"]:
            return self._answer("limited", started, "input_too_large")
        try:
            inputs = json.loads(text)
            # The binding names these inputs by their digest (4.1): other inputs are not this call.
            if digest(inputs) != call.binding.inputs_digest:
                raise ValueError()
            check_payload(operation.inputs, inputs)
        except (ValueError, TypeError, RecursionError):
            return self._answer("refused", started, "input_invalid")
        case = call.binding.run_kind == "case"
        if self.profile == "production" and not case and self._scripted(effect):
            # A real run is never answered by the scripted model or a fixture source here.
            return self._answer("refused", started, "profile_refused")
        if not case:
            kind = "model_calls_per_minute" if effect == "generate" else "source_reads_per_minute"
            if not self._window.admit(kind, self.limits[kind]):
                return self._answer("limited", started, "rate_limited")
        if effect == "generate":
            return self._generate(call, operation, inputs, started, began, case)
        return self._read(call, operation, inputs, started, began)

    def _scripted(self, effect: str) -> bool:
        if effect == "generate":
            return isinstance(self.model, (ScriptedAdapter, AnswersFromExamples))
        return True  # Only the fixture source exists in-process until lane 9A adds its adapter.

    def _generate(
        self,
        call: BrokerCall,
        operation: Operation,
        inputs: dict[str, Any],
        started: str,
        began: float,
        case: bool,
    ) -> Answer:
        prompt = prompt_digest(operation)
        # A case run is always answered from the type's recorded examples (4.2, rule 2).
        adapter: ModelAdapter = self._examples if case else self.model
        try:
            reply = self._ask(adapter, operation, inputs, call.limits.max_model_tokens)
        except PromptTooLarge:
            return self._answer("limited", started, "input_too_large")
        except TimedOut:
            return self._answer("timeout", started, "adapter_timeout")
        except Exception:  # The adapter is a boundary: its failure is recorded, never raised.
            return self._answer("unavailable", started, "model_unavailable")
        if not isinstance(reply, Reply):
            return self._answer("malformed", started, "model_unnamed")
        tokens = (_count(reply.input_tokens), _count(reply.output_tokens))
        if not (_named(reply.requested_model) and _named(reply.served_model)):
            return self._answer("malformed", started, "model_unnamed", tokens=tokens)
        answered = ModelAnswered(reply.requested_model, reply.served_model, prompt)
        if self._timer() - began > TIME_LIMITS["generate"][1]:
            return self._answer("timeout", started, "broker_timeout", answered, tokens)
        if reply.status != "candidate":
            status: Status = "refused" if reply.status == "refused" else "unavailable"
            return self._answer(
                status,
                started,
                "model_unavailable" if status == "unavailable" else None,
                answered,
                tokens,
            )
        return self._output(call, operation, reply.output, started, answered, tokens)

    def _ask(
        self,
        adapter: ModelAdapter,
        operation: Operation,
        inputs: dict[str, Any],
        max_model_tokens: int,
    ) -> Reply:
        for attempt in range(2):
            try:
                if isinstance(adapter, AnswersFromExamples):
                    # The pinned operation's own example goes with this one call.
                    example = json.loads(encoded(operation.fixture_response))
                    return adapter.answer(operation.id, inputs, example)
                if isinstance(adapter, BudgetedModelAdapter):
                    return adapter.invoke_bounded(
                        operation.id, inputs, max_model_tokens=max_model_tokens
                    )
                return adapter.invoke(operation.id, inputs)
            except Unreachable as error:
                if error.connected or attempt:
                    raise
        raise AssertionError("unreachable")

    def _read(
        self,
        call: BrokerCall,
        operation: Operation,
        inputs: dict[str, Any],
        started: str,
        began: float,
    ) -> Answer:
        source = self._source(operation)
        for attempt in range(2):
            try:
                reply = source.read(operation, inputs)
                break
            except Unreachable as error:
                if error.connected or attempt:
                    return self._answer("unavailable", started, "source_unavailable")
            except TimedOut:
                return self._answer("timeout", started, "adapter_timeout")
            except SourceRefused as refused:
                answered = SourceAnswered(source.name, digest(operation), source.data)
                return self._answer(
                    "refused",
                    started,
                    reason_code_for(refused.code),
                    answered,
                )
            except Exception:
                return self._answer("unavailable", started, "source_unavailable")
        answered = SourceAnswered(source.name, reply.version, source.data)
        if self._timer() - began > TIME_LIMITS["read"][1]:
            return self._answer("timeout", started, "broker_timeout", answered)
        return self._output(call, operation, reply.output, started, answered, (0, 0))

    def _output(
        self,
        call: BrokerCall,
        operation: Operation,
        output: object,
        started: str,
        answered: ModelAnswered | SourceAnswered,
        tokens: tuple[int, int],
    ) -> Answer:
        try:
            if not isinstance(output, Mapping):
                raise ValueError()
            text = encoded(dict(output))
            if len(text.encode()) > min(self.limits["output_bytes"], call.limits.max_output_bytes):
                return self._answer("limited", started, "output_too_large", answered, tokens)
            shaped = json.loads(text)
            check_payload(operation.outputs, shaped)
        except (ValueError, TypeError, RecursionError):
            return self._answer("malformed", started, "output_malformed", answered, tokens)
        observation = Observation(digest(shaped), started, self._clock(), answered, *tokens)
        return Answer("ok", observation, shaped)

    def _answer(
        self,
        status: Status,
        started: str,
        reason: str | None,
        answered: ModelAnswered | SourceAnswered | None = None,
        tokens: tuple[int, int] = (0, 0),
    ) -> Answer:
        observation = Observation(None, started, self._clock(), answered, *tokens)
        return Answer(status, observation, None, reason_code=reason)

    def _record(self, call: BrokerCall, answer: Answer, began: float) -> None:
        observation = answer.observation
        answered = observation.answered_by
        self.log.record(
            {
                "time": observation.ended_at,
                "operation": call.operation.id,
                "effect": call.operation.effect,
                "binding": _ids(call.binding),
                "status": answer.status,
                "code": answer.reason_code,
                "input_bytes": _size(call.inputs),
                "output_bytes": len(encoded(answer.output).encode()) if answer.output else 0,
                "milliseconds": round((self._timer() - began) * 1000),
                "answered_by": asdict(answered) if answered is not None else None,
                "input_tokens": observation.input_tokens,
                "output_tokens": observation.output_tokens,
            }
        )


def _size(inputs: Mapping[str, Any]) -> int:
    try:
        return len(encoded(dict(inputs)).encode())
    except (ValueError, TypeError, RecursionError):
        return 0  # Refused as invalid before anything was asked; the line still counts it.


def _count(value: object) -> int:
    return value if type(value) is int and 0 <= value < 10**9 else 0
