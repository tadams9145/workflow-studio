"""An in-process broker for version 2, built to the shared broker interface (section 4).

It performs the source reads against a ``PricingSource`` and the two model operations with
the scripted model, or answers every model operation ``unavailable`` when the model adapter
is ``none``. It is the in-process form of section 4.3 for local work and the test suites;
lane 7D's broker replaces it. Document text and bytes stay inside ``invoke``: the extraction
returns only what was found and where, and digests of each file.
"""

import hashlib
from collections.abc import Callable, Mapping
from typing import Any, Literal

from ..broker.attachment_operations import EXTRACT_REF
from ..broker.attachments import AttachmentBroker
from ..contracts import digest
from ..interfaces.broker import (
    BrokerAnswer,
    BrokerCall,
    ModelAnswered,
    Observation,
    OperationRef,
    SourceAnswered,
    Status,
)
from . import pack
from . import source as contract

ModelSetting = Literal["scripted", "none"]
SOURCE_PREFIX = "source:"
MAX_FILES = 10
MAX_FILE_BYTES = 5 * 1024 * 1024
FIXED_TIME = "2026-11-29T12:00:00+00:00"


# A source adapter's bounded result (lane 9A's ``SourceError``) as the shared answer's status and
# listed reason. Anything else the adapter names is the source declining.
_SOURCE_STATUS: dict[str, tuple[Status, str]] = {
    "unavailable": ("unavailable", "source_unavailable"),
    "timeout": ("timeout", "adapter_timeout"),
    "limited": ("limited", "rate_limited"),
    "malformed": ("malformed", "output_malformed"),
}


def source_operation(read: str) -> OperationRef:
    return OperationRef(
        f"{SOURCE_PREFIX}{read}", digest({"read": read, "contract": "pricing-source@1"}), "read"
    )


def model_operation(operation_id: str) -> OperationRef:
    return OperationRef(operation_id, pack.OPERATION_DIGESTS[operation_id], "generate")


def _jsonable(value: Any) -> Any:
    if isinstance(value, bytes):
        raise TypeError("bytes never leave the broker")
    return value


def _sentence(text: str) -> str:
    """One sentence, ending in exactly one full stop."""
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else f"{text}."


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class InProcessPricingBroker:
    def __init__(
        self,
        source: contract.PricingSource,
        *,
        model: ModelSetting = "scripted",
        clock: Callable[[], str] = lambda: FIXED_TIME,
    ) -> None:
        self.source = source
        self.model = model
        self.clock = clock

    def _answer(
        self,
        status: Any,
        started: str,
        answered: ModelAnswered | SourceAnswered | None,
        output: Mapping[str, Any] | None = None,
        reason: str | None = None,
    ) -> BrokerAnswer:
        return BrokerAnswer(
            status,
            Observation(
                digest(dict(output)) if output is not None else None,
                started,
                self.clock(),
                answered,
            ),
            output,
            reason_code=reason,
        )

    def invoke(self, call: BrokerCall) -> BrokerAnswer:
        started = self.clock()
        operation = call.operation
        if operation.effect == "write":
            return self._answer("refused", started, None)
        try:
            # The binding names these inputs by their digest (4.1): other inputs are not this call.
            bound = digest(dict(call.inputs)) == call.binding.inputs_digest
        except (ValueError, TypeError, RecursionError):
            bound = False
        if not bound:
            return self._answer("refused", started, None, reason="input_invalid")
        if operation.id.startswith(SOURCE_PREFIX):
            read = operation.id.removeprefix(SOURCE_PREFIX)
            if (
                read not in contract.USED_READS
                or read == contract.ATTACHMENT
                or operation != source_operation(read)
            ):
                return self._answer("refused", started, None)
            try:
                # An operation's inputs are fixed by its contract and none is `time_limit`.
                answer = self.source.read(
                    read,
                    **{k: str(v) for k, v in call.inputs.items()},  # type: ignore[arg-type]
                )
            except contract.SourceError as error:
                # Each answer keeps the status section 4.1 gives it, so section 4.4 retries a
                # passed limit and holds a run on a malformed answer, never the other way round.
                status, reason = _SOURCE_STATUS.get(error.status, ("refused", "source_refused"))
                return self._answer(status, started, None, reason=reason)
            seen = SourceAnswered(
                answer.observation.source,
                answer.observation.version,
                "synthetic" if answer.observation.synthetic else "live",
            )
            output = {"data": _jsonable(answer.data), "as_of": answer.observation.as_of.isoformat()}
            return self._answer("ok", started, seen, output)
        if operation.id not in pack.OPERATION_DIGESTS or operation != model_operation(operation.id):
            return self._answer("refused", started, None)
        if self.model == "none":
            return self._answer("unavailable", started, None)
        prompt = pack.EXTRACT_PROMPT if operation.id == pack.EXTRACT else pack.SUMMARY_PROMPT
        seen_model = ModelAnswered(pack.SCRIPTED_MODEL, pack.SCRIPTED_MODEL, digest(prompt))
        if operation.id == pack.EXTRACT:
            return self._extract(call, started, seen_model)
        findings = call.inputs.get("findings", [])
        sentences = [
            {"text": _sentence(str(finding["label"])), "finding": finding["id"]}
            for finding in findings
        ]
        return self._answer("ok", started, seen_model, {"sentences": sentences})

    def _extract(self, call: BrokerCall, started: str, seen: ModelAnswered) -> BrokerAnswer:
        request_id = str(call.inputs["request_id"])
        edition = call.inputs.get("edition")
        params = {"request_id": request_id, **({"edition": str(edition)} if edition else {})}
        files: list[dict[str, Any]] = []
        texts: list[tuple[str, str]] = []
        for index, attachment_id in enumerate(call.inputs.get("attachment_ids", [])):
            entry: dict[str, Any] = {"attachment_id": attachment_id, "read": False}
            files.append(entry)
            if index >= MAX_FILES:
                entry["reason"] = "too_many_files"
                continue
            try:
                answer = self.source.read(
                    contract.ATTACHMENT,
                    attachment_id=str(attachment_id),
                    **params,  # type: ignore[arg-type]
                )
            except contract.SourceError:
                entry["reason"] = "not_available"
                continue
            data = answer.data
            if not isinstance(data, bytes) or len(data) > MAX_FILE_BYTES:
                entry["reason"] = "too_large"
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                entry["reason"] = "unreadable"
                continue
            entry.update(
                read=True,
                media_type=answer.media_type,
                size=len(data),
                bytes_digest=_sha(data),
                text_digest=_sha(text.encode()),
            )
            texts.append((str(attachment_id), text))
        # The scripted model: what a model is asked, in the order it reads.
        if any("Handling: restricted" in text.split("\n") for _, text in texts):
            return self._answer("refused", started, seen)
        lines: list[dict[str, Any]] = []
        for attachment_id, text in texts:
            for number, row in enumerate(text.split("\n"), start=1):
                if not row.startswith("Proposed:"):
                    continue
                parts = row.removeprefix("Proposed:").strip().rsplit("|", 2)
                if len(parts) != 3 or not all(parts) or any(len(p) > 80 for p in parts):
                    return self._answer("malformed", started, seen)
                item, price, currency = parts
                lines.append(
                    {
                        "item": item,
                        "price": price,
                        "currency": currency,
                        "where": {"attachment_id": attachment_id, "line": number},
                    }
                )
        return self._answer("ok", started, seen, {"lines": lines, "files": files})


class DirectExtractionBroker:
    """The private wire form of the in-process attachment operation.

    The release's reference stays on the call. Studio stores the broker's checked
    native answer for recovery and projects it into the version 2 lines/files
    shape only when building the packet. No document bytes or text cross here.
    """

    def __init__(
        self,
        broker: AttachmentBroker,
        clock: Callable[[], str],
        before_dispatch: Callable[[], None],
    ):
        self.broker = broker
        self.clock = clock
        self.before_dispatch = before_dispatch

    def invoke(self, call: BrokerCall) -> BrokerAnswer:
        started = self.clock()
        answered: SourceAnswered | ModelAnswered | None = None
        if (
            call.operation not in (EXTRACT_REF, model_operation(pack.EXTRACT))
            or digest(dict(call.inputs)) != call.binding.inputs_digest
        ):
            return BrokerAnswer("refused", Observation(None, started, self.clock(), None))
        try:
            result = self.broker.extract(
                call.inputs["request_id"],
                edition=call.inputs["edition"],
                notes=call.inputs["notes"],
                pinned=call.inputs["pinned"],
                before_dispatch=self.before_dispatch,
            )
            seen = result.source
            if result.requested_model and result.served_model and result.prompt_digest:
                answered = ModelAnswered(
                    result.requested_model, result.served_model, result.prompt_digest
                )
            elif seen:
                answered = SourceAnswered(
                    seen.source, seen.version, "synthetic" if seen.synthetic else "live"
                )
            if result.status != "ok":
                status = "unavailable" if result.status == "skipped" else result.status
                return BrokerAnswer(status, Observation(None, started, self.clock(), answered))
            wire = result.to_wire(max_output_bytes=call.limits.max_output_bytes)
        except contract.SourceError as error:
            code, reason = _SOURCE_STATUS.get(error.status, ("refused", "source_refused"))
            return BrokerAnswer(
                code, Observation(None, started, self.clock(), answered), reason_code=reason
            )
        return BrokerAnswer("ok", Observation(digest(wire), started, self.clock(), answered), wire)
