"""Pricing review version 2's calls at the broker (``06-SPECS.md`` 4.1, 4.2, 4.4, 4.5, 4.7, 7).

Four kinds, each named by its one canonical reference and nothing else:

- **A source read**, ``pricing_v2.broker.source_operation(read)``: one of the contract's reads.
- **``fetch-attachment``**, ``attachment_operations.FETCH_REF``: one pinned attachment's bytes,
  in lane 9I's download wire form (``Download.to_wire``).
- **``extract-from-attachments``**, ``attachment_operations.EXTRACT_REF``: lane 9I's extraction,
  in its ``Extraction`` wire form. The digest pricing v2 releases pin today names another prompt
  and shape; it is not this operation and is never answered here.
- **The summary**, ``pricing_v2.broker.model_operation(SUMMARY)``: the reference releases pin
  today, answered exactly as the in-process form answers it (the same prompt, shape, scripted
  model and provenance), so a release sees the same draft wherever the broker runs.

Only a call at one of these exact references comes here. Any other reference, whatever its ID,
goes to the operation table, which refuses one it does not hold: an alternate digest or effect is
refused before any source is asked, and a workspace's own operation is still authorized by the
table. Every check that needs no source comes first (the reference, the input size, the binding's
digest of the inputs, the inputs' shape, the model this broker has), so a refused call reaches no
source and spends no ceiling.

A case run is answered from the type's recorded examples (``case_source``), which hold no
synthetic generator and call nothing, never by a configured adapter (4.2, rule 2). A real run is
answered by the configured pricing source, every read within the broker's ceilings; its address
and any credential stay in the broker. In development every answer must be synthetic (AR-10).
The broker's log keeps sizes, times and what answered, never an input, an output or a file.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError

from ..contracts import digest, encoded
from ..interfaces.broker import (
    TIME_LIMITS,
    BrokerAnswer,
    BrokerCall,
    ModelAnswered,
    Observation,
    OperationRef,
    SourceAnswered,
    Status,
)
from ..model_adapter import AnswersFromExamples, ScriptedAdapter
from ..pricing_v2 import pack
from ..pricing_v2 import source as contract
from ..pricing_v2.broker import (
    _SOURCE_STATUS,
    SOURCE_PREFIX,
    InProcessPricingBroker,
    model_operation,
    source_operation,
)
from .attachment_operations import EXTRACT_REF, FETCH_REF
from .attachment_wire import EXTRACTION_OUTPUT_BYTES, MediaType, download_encoded_limit
from .pricing_source import FILE_LIMIT, READS, Fields, Identifier, Sha256, SourceError

if TYPE_CHECKING:
    from .core import Broker

Kind = Literal["read", "fetch", "extract", "summary"]
Answers = Callable[..., BrokerAnswer]


def kind_of(ref: OperationRef) -> Kind | None:
    """Which of version 2's calls a reference names, or ``None`` for the operation table.

    Every ``source:`` name is version 2's (no operation ID holds ``:``). The two attachment
    operations are theirs only at their exact canonical reference."""
    if ref.id.startswith(SOURCE_PREFIX):
        return "read"
    if ref == FETCH_REF:
        return "fetch"
    if ref == EXTRACT_REF:
        return "extract"
    if ref == model_operation(pack.SUMMARY):
        return "summary"
    return None


class FetchInputs(Fields):
    """``DownloadPin.inputs()``: what admission recorded of the one file a reader opens."""

    request_id: Identifier
    edition: Identifier
    attachment_id: Identifier
    expected_digest: Sha256
    size: Annotated[int, Field(ge=0)]
    media_type: MediaType


class ExtractInputs(Fields):
    """What ``AttachmentBroker.extract`` is asked: the request, its pinned edition, the
    request's notes, and the digest admission pinned for each file (``None`` where the source
    gave none)."""

    request_id: Identifier
    edition: Identifier
    notes: Annotated[str, Field(max_length=8 * 1024)] = ""
    pinned: Annotated[dict[Identifier, Sha256 | None], Field(max_length=64)]


class _Finding(Fields):
    id: Identifier
    label: Annotated[str, Field(min_length=1, max_length=500)]


class SummaryInputs(Fields):
    """What version 2's pipeline asks the summary of: each finding's rule and label."""

    findings: Annotated[list[_Finding], Field(max_length=256)]


def perform(
    broker: "Broker", call: BrokerCall, kind: Kind, started: str, began: float
) -> BrokerAnswer:
    answer = _answers(broker, started)
    read = call.operation.id.removeprefix(SOURCE_PREFIX)
    if kind == "read" and (
        read not in contract.USED_READS
        or read == contract.ATTACHMENT
        or call.operation != source_operation(read)
    ):
        return answer("refused", "operation_unknown")
    if len(_text(call.inputs).encode()) > broker.limits["input_bytes"]:
        return answer("limited", "input_too_large")
    try:
        if digest(dict(call.inputs)) != call.binding.inputs_digest:
            raise ValueError("other inputs than the binding names")
        if kind == "read":
            # The values as the pipeline sends them, checked as the source's contract would.
            READS[read].parameters(**{name: str(value) for name, value in call.inputs.items()})
        elif kind == "fetch":
            fetch = FetchInputs.model_validate(dict(call.inputs), strict=True)
        elif kind == "extract":
            extract = ExtractInputs.model_validate(dict(call.inputs), strict=True)
        else:
            SummaryInputs.model_validate(dict(call.inputs), strict=True)
    except (ValueError, TypeError, RecursionError, ValidationError):
        return answer("refused", "input_invalid")
    case = call.binding.run_kind == "case"
    if kind in ("extract", "summary") and not case and not _scripted(broker):
        # No adapter here performs these model steps but the scripted one, which only
        # development holds: with none, or the gateway (not built for them), they answer
        # unavailable, and the run goes on without the draft (4.6).
        return answer("unavailable", "model_unavailable")
    if kind == "summary":
        # Asks no source. A case run is answered by the type's recorded (scripted) answer.
        if not case and not broker._window.admit(
            "model_calls_per_minute", broker.limits["model_calls_per_minute"]
        ):
            return answer("limited", "rate_limited")
        summary: BrokerAnswer = InProcessPricingBroker(
            None,  # type: ignore[arg-type]  # the summary reads nothing
            model="scripted",
            clock=broker._clock,
        ).invoke(call)
        most = min(broker.limits["output_bytes"], call.limits.max_output_bytes)
        if summary.output is not None and len(_text(summary.output).encode()) > most:
            return answer("limited", "output_too_large", summary.observation.answered_by)
        return summary
    source = _source(broker, case)
    if source is None:
        return answer("unavailable", "source_unavailable")
    if not case:
        # A read counts once, here. A fetch or an extraction counts each read it makes, as it
        # makes it, and an extraction its one model call too.
        if kind != "fetch":
            ceiling = "source_reads_per_minute" if kind == "read" else "model_calls_per_minute"
            if not broker._window.admit(ceiling, broker.limits[ceiling]):
                return answer("limited", "rate_limited")
        if kind != "read":
            from .rates import RateLimitedSource  # rates imports core, which imports this

            source = RateLimitedSource(
                source, broker._window, broker.limits["source_reads_per_minute"]
            )
    if kind == "fetch":
        performed = _fetch(broker, call, fetch, source, answer, started, began)
    elif kind == "extract":
        performed = _extract(broker, call, extract, source, answer, started, began)
    else:
        performed = InProcessPricingBroker(source, model="none", clock=broker._clock).invoke(call)
        most = min(broker.limits["output_bytes"], call.limits.max_output_bytes)
        if performed.output is not None and len(_text(performed.output).encode()) > most:
            performed = answer("limited", "output_too_large", performed.observation.answered_by)
    answered = performed.observation.answered_by
    if (
        broker.profile == "development"
        and isinstance(answered, SourceAnswered)
        and answered.data != "synthetic"
    ):
        return answer("refused", "source_refused", answered)
    return performed


def _fetch(
    broker: "Broker",
    call: BrokerCall,
    inputs: FetchInputs,
    source: Any,
    answer: Answers,
    started: str,
    began: float,
) -> BrokerAnswer:
    from .attachments import AttachmentBroker, AttachmentLimits

    most = min(broker.limits["attachment_bytes"], FILE_LIMIT)
    attachments = AttachmentBroker(
        source,
        None,
        limits=AttachmentLimits(
            files=broker.limits["attachments_per_request"], bytes_per_file=most
        ),
    )
    # 4.4, a read's three limits: 10 s for the adapter, shared by the file list and the file,
    # each read given only what is left of it; 15 s for the broker; 20 s for studio's client,
    # which keeps its own (and which the client's transport now holds for the whole call).
    adapter_deadline = began + TIME_LIMITS["read"][0]
    deadline = began + TIME_LIMITS["read"][1]

    def left() -> float:
        remaining = adapter_deadline - broker._timer()
        if remaining <= 0:
            raise SourceError("timeout")
        return remaining

    try:
        manifest, _ = attachments.manifest(
            inputs.request_id, edition=inputs.edition, time_limit=left()
        )
        found = next((f for f in manifest if f.attachment_id == inputs.attachment_id), None)
        if found is None:
            return answer("refused", "source_refused")
        if (found.size, found.media_type) != (inputs.size, inputs.media_type):
            # The source's file is not the one admission pinned.
            return answer("malformed", "output_malformed")
        download = attachments.fetch(
            inputs.request_id,
            found,
            edition=inputs.edition,
            time_limit=left(),
            expected_digest=inputs.expected_digest,
        )
        output = download.to_wire(max_bytes=most)
    except SourceError as error:
        return answer(*_SOURCE_STATUS.get(error.status, ("refused", "source_refused")))
    seen = download.observation
    answered = SourceAnswered(seen.source, seen.version, "synthetic" if seen.synthetic else "live")
    if broker._timer() > deadline:
        return answer("timeout", "broker_timeout", answered)
    bound = min(download_encoded_limit(most), call.limits.max_output_bytes)
    if len(_text(output).encode()) > bound:
        return answer("limited", "output_too_large", answered)
    return BrokerAnswer(
        "ok", Observation(digest(output), started, broker._clock(), answered), output
    )


_EXTRACTION_STATUS: dict[str, tuple[Status, str | None]] = {
    "refused": ("refused", None),
    "malformed": ("malformed", "output_malformed"),
    "limited": ("limited", None),  # notes, the source or a passed limit: no one code fits
    "timeout": ("timeout", "adapter_timeout"),
    "unavailable": ("unavailable", "model_unavailable"),
    "skipped": ("unavailable", "model_unavailable"),
}


def _extract(
    broker: "Broker",
    call: BrokerCall,
    inputs: ExtractInputs,
    source: Any,
    answer: Answers,
    started: str,
    began: float,
) -> BrokerAnswer:
    from .attachments import AttachmentBroker, AttachmentLimits, ScriptedAttachmentModel

    attachments = AttachmentBroker(
        source,
        # The scripted extraction model: a case run's recorded answer, or development's model.
        ScriptedAttachmentModel(),
        limits=AttachmentLimits(
            files=broker.limits["attachments_per_request"],
            bytes_per_file=min(broker.limits["attachment_bytes"], FILE_LIMIT),
        ),
    )
    extraction = attachments.extract(
        inputs.request_id, edition=inputs.edition, notes=inputs.notes, pinned=inputs.pinned
    )
    seen = extraction.source
    answered: SourceAnswered | ModelAnswered | None = None
    if extraction.requested_model and extraction.served_model and extraction.prompt_digest:
        answered = ModelAnswered(
            extraction.requested_model, extraction.served_model, extraction.prompt_digest
        )
    elif seen is not None:
        answered = SourceAnswered(
            seen.source, seen.version, "synthetic" if seen.synthetic else "live"
        )
    if seen is not None and broker.profile == "development" and not seen.synthetic:
        return answer("refused", "source_refused")
    if broker._timer() - began > TIME_LIMITS["extract-from-attachments"][1]:
        return answer("timeout", "broker_timeout", answered)
    if extraction.status != "ok":
        status, reason = _EXTRACTION_STATUS[extraction.status]
        return answer(status, reason, answered)
    try:
        output = extraction.to_wire(
            max_output_bytes=min(
                broker.limits["output_bytes"], call.limits.max_output_bytes, EXTRACTION_OUTPUT_BYTES
            )
        )
    except SourceError as error:
        return answer(
            *_SOURCE_STATUS.get(error.status, ("malformed", "output_malformed")), answered
        )
    return BrokerAnswer(
        "ok", Observation(digest(output), started, broker._clock(), answered), output
    )


def _source(broker: "Broker", case: bool) -> Any:
    if not case:
        return broker.contract_source
    if broker._contract_examples is None:
        from ..pricing_v2.case_source import RecordedPricingSource

        broker._contract_examples = RecordedPricingSource(
            max_attachment_bytes=min(broker.limits["attachment_bytes"], FILE_LIMIT)
        )
    return broker._contract_examples


def _scripted(broker: "Broker") -> bool:
    return isinstance(broker.model, (ScriptedAdapter, AnswersFromExamples))


def _text(value: Any) -> str:
    try:
        return encoded(dict(value))
    except (ValueError, TypeError, RecursionError):
        return ""


def _answers(broker: "Broker", started: str) -> Answers:
    """A refusal or failure: no output, and the listed code that says why."""

    def answer(
        status: Status,
        reason: str | None,
        answered: SourceAnswered | ModelAnswered | None = None,
    ) -> BrokerAnswer:
        observation = Observation(None, started, broker._clock(), answered)
        return BrokerAnswer(status, observation, None, reason_code=reason)

    return answer
