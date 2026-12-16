"""The broker call, its answer, and the intent and receipt around it (``06-SPECS.md`` 4; lane 7D).

``studio`` saves an intent once for a call ID before the first attempt, asks the broker to
perform one operation, and saves one receipt naming the attempt that answered. A receipt is
refused unless a saved intent has its call ID and the same binding apart from the attempt.

The broker client is the only code that may cause a call to leave the service. Nothing here
performs a call. ``UnavailableBroker`` is the fail-closed stand-in: it answers ``unavailable``
to everything, as the ``none`` model adapter does, so a run goes to review without a draft or
is held waiting for its source. It never returns ``ok``.

**Why an answer is not ``ok``.** An answer other than ``ok`` may name its reason with
``reason_code``: one of ``REASON_CODES``, a fixed name that carries no value. The shared answer
holds no free text, so nothing an upstream source or model says, and no source secret, can
cross it. A code that a source sends and this list does not know becomes ``source_refused``
through ``reason_code_for``. Any words a person reads are chosen by ``studio`` from the code.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Literal, Protocol

Effect = Literal["read", "generate", "write"]
Status = Literal["ok", "refused", "unavailable", "malformed", "timeout", "limited"]
RunKind = Literal["real", "case"]
DataMark = Literal["synthetic", "live"]

# Refusal codes.
RECEIPT_UNBOUND = "receipt_unbound"  # no saved intent for this call ID and binding
WRITE_EFFECT_REFUSED = "write_effect_refused"  # Release 1 registers no `write` operation
SERVED_MODEL_MISMATCH = "served_model_mismatch"  # the run is held and an alert raised (SRC-8)

# Reasons an answer is not ``ok``: the broker's own, then the named refusals of the sources it
# serves today (the synthetic fixtures and the Finance desk's checks). Names only, never values.
BROKER_REASONS = frozenset(
    {
        "adapter_timeout",
        "broker_timeout",
        "broker_unavailable",
        "client_timeout",
        "input_invalid",
        "input_too_large",
        "model_unavailable",
        "model_unnamed",
        "operation_unknown",
        "output_malformed",
        "output_too_large",
        "profile_refused",
        "rate_limited",
        "source_unavailable",
    }
)
SOURCE_REFUSED = "source_refused"  # a source declined with a reason this list does not name
SOURCE_REASONS = frozenset(
    {
        SOURCE_REFUSED,
        "stale_source",
        "fixture_unavailable",
        "case_unavailable",
        "customer_unavailable",
        "finance_case_unregistered",
        "finance_release_untrusted",
        "conflicting_source",
        "future_source",
        "incomplete_source",
        "invalid_dossier",
        "invalid_source_time",
        "missing_facts",
        "unsupported_amount",
        "unsupported_change",
        "unsupported_currency",
        "unsupported_document",
        "unsupported_opa",
        "unsupported_policy",
        "unsupported_unit",
    }
)
REASON_CODES: frozenset[str] = BROKER_REASONS | SOURCE_REASONS


def reason_code_for(upstream: object) -> str:
    """The shared code for a source's refusal: its own name if listed, else ``source_refused``."""
    return upstream if isinstance(upstream, str) and upstream in REASON_CODES else SOURCE_REFUSED


@dataclass(frozen=True)
class OperationRef:
    id: str
    digest: str  # the digest that was approved
    effect: Effect


@dataclass(frozen=True)
class Binding:
    workspace: str
    run_id: str
    step_id: str
    call_id: str  # made once for a step's call; the same on every attempt
    attempt: int
    inputs_digest: str
    run_kind: RunKind

    def same_call(self, other: "Binding") -> bool:
        """Equal apart from the attempt number."""
        return (
            self.workspace,
            self.run_id,
            self.step_id,
            self.call_id,
            self.inputs_digest,
            self.run_kind,
        ) == (
            other.workspace,
            other.run_id,
            other.step_id,
            other.call_id,
            other.inputs_digest,
            other.run_kind,
        )


@dataclass(frozen=True)
class CallLimits:
    seconds: float
    max_output_bytes: int
    max_model_tokens: int


# Time limits, innermost first: the adapter's, the broker's, and studio's client (4.4).
TIME_LIMITS: Mapping[str, tuple[int, int, int]] = {
    "generate": (60, 75, 90),
    "read": (10, 15, 20),
    "extract-from-attachments": (120, 135, 150),
}


@dataclass(frozen=True)
class BrokerCall:
    operation: OperationRef
    inputs: Mapping[str, Any] = field(repr=False)
    binding: Binding
    limits: CallLimits


@dataclass(frozen=True)
class ModelAnswered:
    requested: str
    served: str
    prompt_digest: str


@dataclass(frozen=True)
class SourceAnswered:
    name: str
    version: str
    data: DataMark


@dataclass(frozen=True)
class Observation:
    output_digest: str | None
    started_at: str
    ended_at: str
    answered_by: ModelAnswered | SourceAnswered | None
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class BrokerAnswer:
    status: Status
    observation: Observation
    output: Mapping[str, Any] | None = field(default=None, repr=False)
    # Keyword-only, so a subclass's own positional fields and every existing call keep their place.
    reason_code: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if (self.output is not None) != (self.status == "ok"):
            raise ValueError("An answer carries output with `ok` and only with `ok`.")
        if self.reason_code is not None and (
            self.status == "ok" or self.reason_code not in REASON_CODES
        ):
            raise ValueError("A reason is a listed code, on an answer that is not `ok`.")


@dataclass(frozen=True)
class Intent:
    operation: OperationRef
    binding: Binding


@dataclass(frozen=True)
class Receipt:
    operation: OperationRef
    binding: Binding  # names the attempt that answered
    status: Status
    observation: Observation


def receipt_bound(receipt: Receipt, intent: Intent | None) -> bool:
    """A receipt stands only on a saved intent for the same operation and call."""
    return (
        intent is not None
        and intent.operation == receipt.operation
        and intent.binding.same_call(receipt.binding)
        and receipt.binding.attempt >= intent.binding.attempt
    )


def served_as_approved(receipt: Receipt, approved: ModelAnswered) -> bool:
    """False when the model that served, or the prompt's digest, differs from the approval."""
    answered = receipt.observation.answered_by
    if not isinstance(answered, ModelAnswered):
        return False
    return (answered.served, answered.prompt_digest) == (approved.served, approved.prompt_digest)


class BrokerClient(Protocol):
    """Both forms, in-process and service, behave the same (4.3)."""

    def invoke(self, call: BrokerCall) -> BrokerAnswer: ...


class UnavailableBroker:
    """Fail closed: every call is answered ``unavailable`` and nothing leaves the process."""

    def __init__(self, clock: "Clock") -> None:
        self._clock = clock

    def invoke(self, call: BrokerCall) -> BrokerAnswer:
        now = self._clock()
        return BrokerAnswer(
            "unavailable", Observation(None, now, now, None), reason_code="broker_unavailable"
        )


class Clock(Protocol):
    def __call__(self) -> str: ...


# --- An entitled reader's attachment download (06-SPECS 4.1, 4.4, 4.7 and 14) -------------
#
# ``fetch-attachment`` is the one broker call made while a caller waits. It keeps both
# obligations: section 4.1's intent before the first attempt and a receipt for the attempt that
# answered, and section 14's access record for a successful read. All three are new documents
# of their own. They hold identifiers, digests, sizes, statuses and times only, never bytes or
# values, and nothing in the run, its review, its decision or its result is changed.

FETCH_ATTACHMENT = "fetch-attachment"
# The step a download is bound to. No workflow step can have this name (step names start with
# a letter), so a download's call never shares a call ID with a step's.
DOWNLOAD_STEP = "@download"
# A download is a read: 10, 15 and 20 seconds (section 4.4). All attempts share studio's 20.
# The most a fetch answer may be on the wire is lane 9I's one formula,
# ``workflow_studio_server.broker.attachment_wire.download_encoded_limit``; nothing here repeats it.
DOWNLOAD_ATTEMPTS = 3


@dataclass(frozen=True)
class DownloadPin:
    """What admission recorded of one file, and all a download call is computed from."""

    request_id: str
    edition: str
    attachment_id: str
    bytes_digest: str
    size: int
    media_type: str

    def inputs(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "edition": self.edition,
            "attachment_id": self.attachment_id,
            "expected_digest": self.bytes_digest,
            "size": self.size,
            "media_type": self.media_type,
        }


def inputs_digest(inputs: Mapping[str, Any]) -> str:
    """The digest studio's other calls use: sha256 of the canonical JSON."""
    text = json.dumps(dict(inputs), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def download_binding(
    workspace: str, run_id: str, call_id: str, attempt: int, pin: DownloadPin, run_kind: RunKind
) -> Binding:
    return Binding(
        workspace, run_id, DOWNLOAD_STEP, call_id, attempt, inputs_digest(pin.inputs()), run_kind
    )


class DownloadLedger(Protocol):
    """Where a download's records go. Each method is its own committed write."""

    def save_intent(self, intent: Intent) -> None:
        """Before the first attempt. A standby refuses it, and then nothing is fetched."""
        ...

    def save_receipt(self, receipt: Receipt) -> None:
        """After the call, whatever its status. Holds the observation, never the file."""
        ...

    def record_access(self, receipt: Receipt) -> None:
        """Section 14's access record, for a verified file the reader is still entitled to.
        It runs the reader's second check in its own transaction and raises if that fails."""
        ...


TRANSIENT: frozenset[str] = frozenset({"unavailable", "timeout", "limited"})


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _studio_answer(status: Status, reason: str, started: str, ended: str) -> BrokerAnswer:
    """What studio records when the broker gave no answer it can use. Nothing in it claims to
    be the broker's: no output, no output digest and nothing named as having answered."""
    return BrokerAnswer(status, Observation(None, started, ended, None), reason_code=reason)


def fetch_for_reader(
    broker: BrokerClient,
    ledger: DownloadLedger,
    operation: OperationRef,
    binding_for: Callable[[int], Binding],
    inputs: Mapping[str, Any],
    limits: CallLimits,
    verified: Callable[[BrokerAnswer], bool],
    *,
    timer: Callable[[], float] = monotonic,
    clock: Callable[[], str] = _now,
) -> BrokerAnswer | None:
    """One download, in order: intent, attempts, receipt, then the access record.

    The caller has already decided the reader is entitled (section 14); a refused reader never
    reaches this, so no intent, call or record exists for them.

    Attempts: at most ``DOWNLOAD_ATTEMPTS`` of one call, all inside ``limits.seconds`` (studio's
    20 for a read). A broker that raises, such as a lost connection (``BrokerUnreachable``), is
    ``unavailable`` with ``broker_unavailable``. An answer that arrives after the budget is a
    ``timeout`` with ``client_timeout`` and is never used. Both are tried again while attempts
    and time remain, and the receipt then names the last attempt.

    ``verified`` is studio's own check of an ``ok`` answer against the pin, with lane 9I's
    decoder. It failing or raising rejects the answer. The answer is returned only when it is
    ``ok``, verified, and its access record was written; otherwise ``None`` and no access record.
    """
    if operation.id != FETCH_ATTACHMENT or operation.effect != "read":
        raise ValueError("Only fetch-attachment is a reader's download.")
    first = binding_for(1)
    ledger.save_intent(Intent(operation, first))
    deadline = timer() + limits.seconds
    answer: BrokerAnswer | None = None
    binding = first
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        remaining = deadline - timer()
        if remaining <= 0:
            break  # no attempt starts once the budget is spent
        binding = binding_for(attempt)
        if not first.same_call(binding) or binding.attempt != attempt:
            raise ValueError("Every attempt is the same call, numbered in order.")
        # Each attempt may wait only for what is left of the one budget, never the approved
        # maximum again. The binding, and so the receipt, is the same whatever the wait.
        bounded = replace(limits, seconds=min(limits.seconds, remaining))
        started = clock()
        try:
            answer = broker.invoke(BrokerCall(operation, inputs, binding, bounded))
        except Exception:
            answer = _studio_answer("unavailable", "broker_unavailable", started, clock())
        else:
            if timer() > deadline:
                answer = _studio_answer("timeout", "client_timeout", started, clock())
        if answer.status not in TRANSIENT:
            break
    if answer is None:
        # A budget spent before the first attempt: nothing was asked of the broker.
        now = clock()
        answer = _studio_answer("timeout", "client_timeout", now, now)
    receipt = Receipt(operation, binding, answer.status, answer.observation)
    if not receipt_bound(receipt, Intent(operation, first)):
        raise ValueError("The receipt does not match its intent.")
    ledger.save_receipt(receipt)
    if answer.status != "ok":
        return None
    try:
        accepted = verified(answer)
    except Exception:
        accepted = False
    if not accepted:
        return None
    ledger.record_access(receipt)
    return answer
