"""``studio``'s side of the broker (``06-SPECS.md`` 4.1, 4.4 and 10).

For each step's call it saves an intent once, before the first attempt, under a call ID that is
the same on every attempt. It keeps the three model limits, which are checked before a model is
called. It retries as section 4.4 says, and it saves one receipt naming the attempt that
answered, refused unless a saved intent has the same call and binding. If the model that served,
or the prompt's digest, differs from what was approved, the run is held and an alert is raised.
"""

import json
import logging
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

from .. import dispatch
from ..contracts import Denied, Operation, digest, encoded
from ..dispatch import MAX_ATTEMPTS
from ..dispatch import call_id as call_id
from ..interfaces.broker import (
    RECEIPT_UNBOUND,
    SERVED_MODEL_MISMATCH,
    TIME_LIMITS,
    Binding,
    BrokerCall,
    CallLimits,
    Intent,
    ModelAnswered,
    Observation,
    OperationRef,
    Receipt,
    RunKind,
    SourceAnswered,
    receipt_bound,
    served_as_approved,
)
from ..interfaces.limits import LIMITS
from . import refusals, reservations
from .adapters import prompt_digest
from .core import Answer, BrokerLog
from .reservations import Attempt
from .table import OperationTable, reference

if TYPE_CHECKING:
    from ..runtime import WorkflowRuntime

# Statuses after which a call is tried again (4.4): twice more, under the same call ID.
_TRANSIENT = frozenset({"unavailable", "timeout", "limited"})
_log = logging.getLogger("workflow_studio_server.broker.client")


class BrokerLike(Protocol):
    """The in-process broker, or studio's connection to the broker service."""

    log: BrokerLog

    def invoke(self, call: BrokerCall) -> Answer: ...

    def source_version(self, workspace: str, operation: Operation) -> Mapping[str, Any] | None: ...


class Refusal(Exception):
    """A named refusal for the step: a source's own, a hold, or a broken binding."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


class StillUnavailable(Exception):
    """A read stayed unavailable after its retries. The worker decides what happens next."""


class WaitForSource(Exception):
    """Hold the run as waiting for the source and try the read again later (4.4)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class StepCall:
    """The binding of the step whose operation is being called, and what answered it."""

    workspace: str
    run_id: str
    step_id: str
    run_kind: RunKind
    # Whether the run's worker can hold this read and try it later (a durable real run), and
    # whether this is the read that admits the request rather than one later in the run.
    durable: bool = False
    admission: bool = False
    receipt: Receipt | None = None
    reason: str | None = None
    dispatch: dict[str, Any] | None = None
    reserved: Attempt | None = None
    local_guard: Callable[[], None] | None = None


_STEP: ContextVar[StepCall | None] = ContextVar("broker_step", default=None)


def _ref(value: Mapping[str, Any]) -> OperationRef:
    return OperationRef(value["id"], value["digest"], value["effect"])


def _binding(value: Mapping[str, Any]) -> Binding:
    return Binding(**value)


def _observation(value: Mapping[str, Any]) -> Observation:
    answered = value.get("answered_by")
    who: ModelAnswered | SourceAnswered | None = None
    if isinstance(answered, dict) and "prompt_digest" in answered:
        who = ModelAnswered(**answered)
    elif isinstance(answered, dict):
        who = SourceAnswered(**answered)
    return Observation(**{**value, "answered_by": who})


def _matches_output(receipt: Receipt, content_digest: str | None) -> bool:
    """An optional model step without a usable draft contributes only an empty payload."""
    if receipt.status == "ok":
        return bool(content_digest) and receipt.observation.output_digest == content_digest
    return (
        receipt.operation.effect == "generate"
        and receipt.status in {"refused", "unavailable", "malformed", "timeout", "limited"}
        and content_digest == digest({})
    )


class BrokerClient:
    def __init__(
        self,
        studio: "WorkflowRuntime",
        broker: BrokerLike,
        *,
        limits: Mapping[str, int] | None = None,
        retry_pause: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        timer: Callable[[], float] = time.monotonic,
    ) -> None:
        self._studio = studio
        self.broker = broker
        self.limits = dict(
            limits
            if limits is not None
            else {n: v.default for n, v in LIMITS.items() if v.keeper == "broker_client"}
        )
        self.retry_pause = retry_pause
        self._sleep = sleep
        self._timer = timer

    # --- binding a step -------------------------------------------------------------------

    @contextmanager
    def bound(self, call: StepCall) -> Iterator[StepCall]:
        token = _STEP.set(call)
        try:
            yield call
        finally:
            _STEP.reset(token)

    def prepare(self, step: StepCall, operation: Operation, values: dict[str, Any]) -> None:
        """Join the transaction that makes the step dispatching, before it can issue I/O."""
        step.reserved = self._reserve(step, reference(operation), digest(values))

    def legacy_charges(self, slot: dict[str, Any], count: int) -> list[dict[str, Any]]:
        intent = slot["intent"]
        binding = _binding(intent["binding"])
        if intent["operation"]["effect"] == "generate" and binding.run_kind == "real":
            return reservations.legacy(self._studio, binding, self.limits, count, _today())
        # A 24-hour hold can have at most 30 windows (six sub-hour waits, then hourly).
        if count > 30 * MAX_ATTEMPTS:
            raise dispatch.invalid()
        return [
            {"attempt": i + 1, "day": None, "reserved": 0, "status": "legacy_unknown"}
            for i in range(count)
        ]

    def check_charges(self, slot: dict[str, Any], ledger: dict[str, Any]) -> None:
        intent = slot["intent"]
        binding = _binding(intent["binding"])
        if intent["operation"]["effect"] == "generate" and binding.run_kind == "real":
            reservations.verify(self._studio, binding, ledger)

    def _reserve(self, step: StepCall | None, ref: OperationRef, inputs_digest: str) -> Attempt:
        studio = self._studio
        if step is None:
            binding = Binding("", "", "", "call_" + uuid4().hex[:24], 1, inputs_digest, "real")
            if ref.effect == "generate":
                with studio.store.write():
                    return reservations.reserve(studio, self.limits, binding, False, _today())
            return Attempt(binding, False)
        workspace = step.workspace
        key = call_id(workspace, step.run_id, step.step_id)
        binding = Binding(
            workspace, step.run_id, step.step_id, key, 1, inputs_digest, step.run_kind
        )
        slot = step.dispatch
        with studio.store.write():
            intent = asdict(Intent(ref, binding))
            saved = studio.get("broker_intent", key, workspace, required=False)
            ledger = studio.get("broker_attempts", key, workspace, required=False)
            if (saved is None) != (ledger is None) or (saved is not None and saved != intent):
                raise Refusal(RECEIPT_UNBOUND, "This step's call does not match its saved intent.")
            if saved is None:
                studio.put("broker_intent", key, workspace, intent)
            ledger = ledger or {"attempts": 0}
            count = ledger["attempts"]
            window = 0
            if slot is not None:
                window = slot["window"]
                if saved and "generation" not in ledger:
                    # A due hold written before reservations carries a cumulative read
                    # count. Preserve that count when opening its next retry window.
                    prior = studio.get("run", step.run_id, workspace)
                    if (
                        prior["_execution"]["version"] != 1
                        or ref.effect != "read"
                        or not window
                        or set(ledger) != {"attempts"}
                        or not 1 <= count <= MAX_ATTEMPTS * window
                    ):
                        raise dispatch.invalid()
                    ledger["charges"] = self.legacy_charges(slot, count)
                if (
                    slot["intent"] != intent
                    or ledger.get("generation", slot["generation"]) != slot["generation"]
                    or ledger.get("receipt_id") is not None
                    or ledger.get("window", 0) > window
                ):
                    raise dispatch.invalid()
                ledger.update(generation=slot["generation"], dispatch=digest(slot))
            # A due source hold opens one new window. A restart never does.
            in_window = ledger.get("in_window", count) if ledger.get("window", 0) == window else 0
            if slot is not None and in_window >= MAX_ATTEMPTS:
                attempt = Attempt(replace(binding, attempt=count), True, refusal="retry_limit")
            else:
                binding = replace(binding, attempt=count + 1)
                last = in_window + 1 >= MAX_ATTEMPTS
                attempt = (
                    reservations.reserve(studio, self.limits, binding, last, _today())
                    if ref.effect == "generate" and step.run_kind != "case"
                    else Attempt(binding, last)
                )
                if attempt.refusal and count:
                    # A local refusal does not manufacture another provider attempt.
                    attempt = replace(attempt, binding=replace(binding, attempt=count))
                else:
                    ledger.pop("legacy_pre_dispatch", None)
                    ledger.update(attempts=count + 1, window=window, in_window=in_window + 1)
                    if slot is not None:
                        ledger.setdefault("charges", []).append(
                            {
                                "attempt": count + 1,
                                "day": attempt.day,
                                "reserved": attempt.tokens,
                                "status": "limited" if attempt.refusal else "reserved",
                            }
                        )
            if attempt.refusal == "model_budget_spent":
                self.broker.log.alert("model_budget_spent", None)
            studio.put("broker_attempts", key, workspace, ledger)
            return attempt

    @contextmanager
    def _local_owner(self, step: StepCall | None) -> Iterator[None]:
        """Fence retries and model accounting before touching a possibly closed store."""
        if step is None or step.local_guard is None:
            yield
            return
        with self._studio.lock:
            try:
                step.local_guard()
            except Denied as error:
                raise Refusal(error.code, error.message, error.status) from None
            yield

    def _attempt(self, ref: OperationRef, inputs_digest: str) -> Attempt:
        step = _STEP.get()
        if step is None or step.dispatch is None:
            with self._local_owner(step):
                return self._reserve(step, ref, inputs_digest)
        with self._studio.lock:
            try:
                dispatch.guard(self._studio, step.workspace, step.run_id, step.dispatch)
                if step.reserved is None:
                    return self._reserve(step, ref, inputs_digest)
                attempt, step.reserved = step.reserved, None
                if (
                    step.dispatch["intent"]["operation"] != asdict(ref)
                    or inputs_digest != attempt.binding.inputs_digest
                ):
                    raise dispatch.invalid()
                return attempt
            except Denied as error:
                raise Refusal(error.code, error.message, error.status) from None

    def _settle(self, attempt: Attempt, answer: Answer) -> None:
        step = _STEP.get()
        if attempt.refusal or (not attempt.day and (step is None or not step.dispatch)):
            return
        tokens = answer.observation.input_tokens + answer.observation.output_tokens
        with self._local_owner(step), self._studio.store.write():
            if step is not None and step.dispatch is not None:
                try:
                    ledger = dispatch.guard(
                        self._studio, step.workspace, step.run_id, step.dispatch
                    )
                except Denied as error:
                    raise Refusal(error.code, error.message, error.status) from None
                key = attempt.binding.call_id
                charge = ledger["charges"][-1]
                if (
                    ledger["attempts"] != attempt.binding.attempt
                    or ledger["dispatch"] != digest(step.dispatch)
                    or charge["attempt"] != attempt.binding.attempt
                    or charge["status"] != "reserved"
                ):
                    raise Refusal(RECEIPT_UNBOUND, "The answer has no current reservation.")
                charge.update(status=answer.status, reported=tokens)
                self._studio.put("broker_attempts", key, step.workspace, ledger)
            reservations.settle(self._studio, attempt, tokens)

    def _call(
        self,
        operation: Operation,
        ref: OperationRef,
        inputs: dict[str, Any],
        binding: Binding,
        *,
        tokens: int = 0,
        remaining: Callable[[], float] | None = None,
    ) -> Answer:
        effect = "generate" if ref.effect == "generate" else "read"
        seconds = TIME_LIMITS[effect][2]
        began = self._timer()
        try:
            self._scope(operation)
            # Compute the time left after input reconstruction and scope checks.
            # The remote broker shares this allowance between identity and transport.
            budget = seconds if remaining is None else min(seconds, remaining())
            if budget <= 0:
                stamp = datetime.now(UTC).isoformat()
                return Answer(
                    "timeout", Observation(None, stamp, stamp, None), reason_code="client_timeout"
                )
            limits = self._call_limits(budget)
            if tokens:
                limits = replace(limits, max_model_tokens=tokens)
            answer = self.broker.invoke(BrokerCall(ref, inputs, binding, limits))
        except Exception:  # A lost connection or an error in the broker itself.
            stamp = datetime.now(UTC).isoformat()
            return Answer(
                "unavailable",
                Observation(None, stamp, stamp, None),
                reason_code="broker_unavailable",
            )
        if self._timer() - began > seconds or (remaining is not None and remaining() <= 0):
            return Answer("timeout", answer.observation, reason_code="client_timeout")
        if answer.status == "ok" and (
            answer.observation.output_digest != digest(dict(answer.output or {}))
            or not isinstance(
                answer.observation.answered_by,
                ModelAnswered if ref.effect == "generate" else SourceAnswered,
            )
        ):
            raise Refusal(RECEIPT_UNBOUND, "The broker observation does not match its answer.")
        return answer

    def _scope(self, operation: Operation, workspace: str | None = None) -> None:
        """Put a workspace's own approved operation in the in-process broker's table for that
        workspace, after checking its signed approval at this digest; forget it otherwise.

        The broker never takes a definition from a call. A shipped operation needs nothing
        here, and the service form takes no workspace operations at all (table.py)."""
        table = getattr(self.broker, "table", None)
        if not isinstance(table, OperationTable) or table.shipped(operation.id):
            return
        step = _STEP.get()
        scope = workspace or (step.workspace if step is not None else "")
        if not scope:
            return
        try:
            self._studio._assert_approved(scope, operation)
        except Denied:
            table.revoke(scope, operation.id)
            return
        table.approve(scope, operation)

    def _call_limits(self, seconds: float) -> CallLimits:
        return CallLimits(seconds, 1024 * 1024, self.limits["model_tokens_per_run"])

    def _remember(
        self, ref: OperationRef, binding: Binding, answer: Answer, reason: str | None = None
    ) -> Receipt:
        """Keep what answered the step's call, and why it was not ``ok``: the answer's listed
        code, or the client's own code for a model limit it kept before calling."""
        receipt = Receipt(ref, binding, answer.status, answer.observation)
        step = _STEP.get()
        if step is not None:
            step.receipt = receipt
            step.reason = reason or answer.reason_code
        return receipt

    # --- model calls ----------------------------------------------------------------------

    def generate(
        self, operation: Operation, values: Mapping[str, Any]
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        """A schema-valid draft or none, and what answered, as the step's model evidence."""
        ref = reference(operation)
        inputs = json.loads(encoded(dict(values)))
        inputs_digest = digest(values)
        answer: Answer | None = None
        receipt: Receipt | None = None
        for index in range(MAX_ATTEMPTS):
            if index:
                self._sleep(self.retry_pause)
            attempt = self._attempt(ref, inputs_digest)
            binding = attempt.binding
            if attempt.refusal is not None:
                stamp = datetime.now(UTC).isoformat()
                answer = Answer("limited", Observation(None, stamp, stamp, None))
                receipt = self._remember(ref, binding, answer, attempt.refusal)
                break
            answer = self._call(operation, ref, inputs, binding, tokens=attempt.tokens)
            self._settle(attempt, answer)
            receipt = self._remember(ref, binding, answer)
            if attempt.last or answer.status not in _TRANSIENT:
                break
        assert answer is not None and receipt is not None
        answered = answer.observation.answered_by
        if answer.status in ("ok", "refused") and isinstance(answered, ModelAnswered):
            approved = ModelAnswered(
                answered.requested, answered.requested, prompt_digest(operation)
            )
            if not served_as_approved(receipt, approved):
                self.broker.log.alert(SERVED_MODEL_MISMATCH, receipt.binding)
                _log.warning("broker_alert", extra={"alert": SERVED_MODEL_MISMATCH})
                raise Refusal(
                    SERVED_MODEL_MISMATCH,
                    "The model that answered, or its prompt, is not the approved one. "
                    "The run is held for a person.",
                )
        if (
            answer.status == "ok"
            and attempt.day
            and answer.observation.input_tokens + answer.observation.output_tokens > attempt.tokens
        ):
            # Settlement has already charged all reported usage. An adapter ignoring
            # the call's ceiling cannot contribute a draft or earn another retry.
            answer = Answer("limited", replace(answer.observation, output_digest=None))
            self._remember(ref, binding, answer, LIMITS["model_tokens_per_run"].code)
        evidence = {"status": "unavailable", "requested_model": "unknown", "served_model": "none"}
        if isinstance(answered, ModelAnswered):
            evidence.update(requested_model=answered.requested, served_model=answered.served)
        if answer.status == "ok":
            evidence["status"] = "candidate"
            return dict(answer.output or {}), evidence
        if answer.status in ("refused", "malformed"):
            evidence["status"] = "refused"
        return None, evidence

    # --- source reads ---------------------------------------------------------------------

    def read(self, operation: Operation, values: Mapping[str, Any]) -> dict[str, Any]:
        ref = reference(operation)
        inputs = json.loads(encoded(dict(values)))
        inputs_digest = digest(values)
        answer: Answer | None = None
        for _ in range(MAX_ATTEMPTS):
            attempt = self._attempt(ref, inputs_digest)
            if attempt.refusal:
                raise WaitForSource("source_unavailable")
            answer = self._call(operation, ref, inputs, attempt.binding)
            self._settle(attempt, answer)
            self._remember(ref, attempt.binding, answer)
            if attempt.last or answer.status not in _TRANSIENT:
                break
        assert answer is not None
        if answer.status == "ok":
            return dict(answer.output or {})
        step = _STEP.get()
        holdable = step is not None and step.durable and step.run_kind == "real"
        if answer.status in ("refused", "malformed"):
            # At admission the request is refused and nothing is tried again. Later in a run a
            # refusal is most often a passing fault in the source: the run waits for it (4.4).
            if holdable and step is not None and not step.admission:
                raise WaitForSource(answer.reason_code or f"source_{answer.status}")
            if answer.status == "malformed":
                raise Refusal(
                    "source_malformed",
                    "The source's answer did not fit this operation. No result was published.",
                )
            # The words are studio's own, chosen from the listed code (refusals.py).
            raise Refusal(*refusals.text(operation, answer.reason_code, inputs))
        if holdable:
            raise WaitForSource(answer.reason_code or "source_unavailable")
        raise StillUnavailable()

    @property
    def remote(self) -> bool:
        """Whether the broker is the separate service, with no local source of any kind."""
        from .remote import RemoteBroker

        return isinstance(self.broker, RemoteBroker)

    def read_snapshot(self, step: StepCall, operation: Operation) -> dict[str, str] | None:
        """The source's version as the broker answered the step's own read: the version and
        data mark it named, at the time it answered. ``None`` if the read named no source."""
        receipt = step.receipt
        if receipt is None or receipt.status != "ok":
            return None
        answered = receipt.observation.answered_by
        if not isinstance(answered, SourceAnswered):
            return None
        return _snapshot(operation, answered, receipt.observation.ended_at)

    def reread(
        self,
        workspace: str,
        run: Mapping[str, Any],
        receipt: Mapping[str, Any],
        operation: Operation,
        remaining: Callable[[], float] | None = None,
    ) -> dict[str, str] | None:
        """Read the receipt's source again, through the broker's one route, with exactly the
        inputs the receipt was computed from, and say what version the source holds now.
        All sources in the confirmation share the caller's monotonic countdown.
        ``None`` when that cannot be established: the caller refuses."""
        try:
            values = self._studio.step_inputs(workspace, run, receipt["node_id"])
            if digest(values) != receipt["request_digest"]:
                return None
            ref = reference(operation)
            inputs = json.loads(encoded(values))
            binding = Binding(
                workspace,
                str(run["id"]),
                f"{receipt['node_id']}.freshness",
                "call_" + uuid4().hex[:24],
                1,
                digest(values),
                "real",
            )
            answer = self._call(operation, ref, inputs, binding, remaining=remaining)
        except Exception:
            return None
        answered = answer.observation.answered_by
        if answer.status != "ok" or not isinstance(answered, SourceAnswered):
            return None
        return _snapshot(operation, answered, answer.observation.ended_at)

    def source_version(self, workspace: str, operation: Operation) -> Mapping[str, Any] | None:
        """The freshness check's read of a source's version, through the broker."""
        try:
            self._scope(operation, workspace)
            return self.broker.source_version(workspace, operation)
        except Exception:
            return None

    # --- receipts -------------------------------------------------------------------------

    def save_receipt(
        self,
        write: Callable[[str, str, dict[str, Any]], None],
        receipt_id: str,
        step: StepCall,
        *,
        content_digest: str | None = None,
    ) -> None:
        """Save the step's broker receipt inside the step's own commit."""
        receipt = step.receipt
        if receipt is None:
            if step.dispatch is not None:
                raise Denied(RECEIPT_UNBOUND, "The operation has no broker receipt.", 409)
            return
        intent = self._intent(step.workspace, receipt.binding.call_id)
        if intent is None or not receipt_bound(receipt, intent):
            raise Denied(RECEIPT_UNBOUND, "The broker receipt has no matching saved intent.", 409)
        if not _matches_output(receipt, content_digest):
            raise Denied(RECEIPT_UNBOUND, "The step output does not match its broker answer.", 409)
        body = asdict(receipt)
        body["reason"] = step.reason
        if step.dispatch is not None:
            key = receipt.binding.call_id
            ledger = self._studio.get("broker_attempts", key, step.workspace)
            if (
                ledger.get("dispatch") != digest(step.dispatch)
                or ledger.get("receipt_id") is not None
                or ledger["attempts"] != receipt.binding.attempt
                or step.dispatch["intent"] != asdict(intent)
            ):
                raise Denied(RECEIPT_UNBOUND, "The answer has no current reservation.", 409)
            # The marker, broker observation, step receipt and run advance commit together.
            ledger.update(
                receipt_id=receipt_id, receipt_digest=digest(body), content_digest=content_digest
            )
            write("broker_attempts", key, ledger)
        write("broker_receipt", receipt_id, body)

    def _intent(self, workspace: str, key: str) -> Intent | None:
        saved = self._studio.get("broker_intent", key, workspace, required=False)
        if saved is None:
            return None
        return Intent(_ref(saved["operation"]), _binding(saved["binding"]))

    def verify(self, workspace: str, receipt: Mapping[str, Any]) -> None:
        """A step receipt with a broker receipt must agree with it and with the saved intent."""
        saved = self._studio.get("broker_receipt", receipt["id"], workspace, required=False)
        key = call_id(workspace, receipt["run_id"], receipt["node_id"])
        ledger = self._studio.get("broker_attempts", key, workspace, required=False)
        if saved is None:
            if ledger is not None or self._studio.get(
                "broker_intent", key, workspace, required=False
            ):
                raise Denied(
                    "evidence_integrity", "The operation's broker receipt is missing.", 409
                )
            return
        try:
            bound = Receipt(
                _ref(saved["operation"]),
                _binding(saved["binding"]),
                saved["status"],
                _observation(saved["observation"]),
            )
            binding = bound.binding
            ok = (
                binding.call_id == key
                and receipt_bound(bound, self._intent(workspace, key))
                and _matches_output(bound, receipt["content_digest"])
                and ledger is not None
                and ledger["attempts"] == binding.attempt
                and (
                    "generation" not in ledger
                    or (
                        ledger["receipt_id"] == receipt["id"]
                        and ledger["receipt_digest"] == digest(saved)
                        and ledger["content_digest"] == receipt["content_digest"]
                    )
                )
                and binding.workspace == workspace
                and binding.run_id == receipt["run_id"]
                and binding.step_id == receipt["node_id"]
                and bound.operation.id == receipt["operation_id"]
            )
            same_inputs = binding.inputs_digest == receipt["request_digest"]
        except (KeyError, TypeError, ValueError):
            ok = same_inputs = False
        if not ok:
            raise Denied("evidence_integrity", "The receipt failed its integrity check.", 409)
        if not same_inputs:
            # The step's receipt names other inputs than the broker was asked about: it was
            # computed from other evidence, which lane 7I names (evidence.py).
            from ..evidence import _mismatch

            raise _mismatch()

    def receipt_for(self, workspace: str, receipt_id: str) -> dict[str, Any] | None:
        return self._studio.get("broker_receipt", receipt_id, workspace, required=False)


def _snapshot(operation: Operation, answered: SourceAnswered, observed_at: str) -> dict[str, Any]:
    """A remote source's observation, keeping two times apart: the source's own as-of time,
    where the answer carries one, and the time the broker observed the answer.

    The shared answer (``interfaces.broker.SourceAnswered``) carries the source's name, version
    and data mark, and no as-of time of its own. So today what can be established is the version
    and data mark the source named, and when the broker saw them: ``source_as_of`` is ``None``
    and evidence ages from the broker's observation (``as_of_basis``), not from the data."""
    upstream = getattr(answered, "as_of", None)
    source_as_of = upstream if isinstance(upstream, str) and upstream else None
    return {
        "operation_id": operation.id,
        "version": answered.version,
        "data": answered.data,
        "as_of": source_as_of or observed_at,
        "as_of_basis": "source" if source_as_of else "broker_observation",
        "source_as_of": source_as_of,
        "observed_at": observed_at,
    }


def _today() -> str:
    return datetime.now(UTC).date().isoformat()
