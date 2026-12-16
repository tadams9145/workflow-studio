"""Version 2's calls through the broker service, checked before studio uses them (lane 9B).

06-SPECS 4.3: with the broker as its own service, studio holds no source credential and no
model adapter. Every read and model call of a run goes out as one ``BrokerCall`` through
``broker.remote.RemoteBroker``, and every file a reviewer downloads as one more. This module is
studio's side of that, and trusts nothing in an answer it has not checked:

- **Only canonical references go out.** A contract read at ``source_operation(read)``, the
  summary at its approved digest (``model_operation``), and lane 9I's extraction at
  ``attachment_operations.EXTRACT_REF``. Anything else, including the extraction digest that
  version 2 releases pin, is refused here before anything is sent: such a release runs through
  the service without extraction ("not verified", which changes no route). A download goes
  through ``fetch_for_reader`` at ``FETCH_REF``, never as one of a run's calls.
- **Each answer is checked.** Its status and reason are the shared ones; its output digest is
  the one its observation names; it was answered by a source named ``pricing`` or by a model
  with the approved prompt's digest; its output has exactly its contract's shape within the
  call's size limit; and its data mark is one ``attachment_operations.source_mark_allowed``
  lets studio accept: never live in development, always synthetic for a case run, and always
  the mark the request was admitted with. An answer that fails becomes a local ``malformed``
  answer, so the run is held and nothing in it is used. The receipt of every call stays bound
  to its saved intent in ``pipeline.Calls``.
- **A downloaded file** goes through ``admission.download_through_broker``, which calls
  ``check_download`` before lane 9I's decoder: its size bound, its output digest, the source
  name and the mark the run was admitted with (its own, or its receipts' for a run admitted
  before the mark was kept; a run with neither is refused, never guessed).
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from ..broker.attachment_operations import (
    EXTRACT_REF,
    AttachmentOperationRefused,
    Profile,
    served_as_approved,
    source_mark_allowed,
)
from ..broker.attachment_operations import canonical as attachment_operation
from ..broker.attachment_wire import download_encoded_limit
from ..broker.attachments import Download, Extraction
from ..broker.pricing_source import FILE_LIMIT, READS
from ..contracts import digest
from ..interfaces.broker import (
    REASON_CODES,
    BrokerAnswer,
    BrokerCall,
    BrokerClient,
    DataMark,
    ModelAnswered,
    Observation,
    SourceAnswered,
)
from . import pack
from . import source as contract
from .broker import model_operation, source_operation
from .pipeline import Calls, CallsExtractor, Extractor
from .rules import Facts

STATUSES = frozenset({"ok", "refused", "unavailable", "malformed", "timeout", "limited"})
SOURCE_NAME = "pricing"
Kind = Literal["read", "summarise", "extract"]


class Unchecked(Exception):
    """An answer studio cannot use. Its message names the check, never a value."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def canonical(operation: Any) -> Kind | None:
    """What a reference studio sends as one of a run's calls is for, or ``None`` for one it
    does not send: any other ID, digest or effect, the extraction digest version 2 releases pin
    for in-process extraction, and the download (``fetch_for_reader`` sends that)."""
    if operation.id.startswith("source:"):
        read = operation.id.removeprefix("source:")
        if (
            read in contract.USED_READS
            and read != contract.ATTACHMENT
            and operation == source_operation(read)
        ):
            return "read"
        return None
    if operation == model_operation(pack.SUMMARY):
        return "summarise"
    try:
        return "extract" if attachment_operation(operation) == "extract" else None
    except AttachmentOperationRefused:
        return None


def _size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode())


def _check(condition: bool, what: str) -> None:
    if not condition:
        raise Unchecked(what)


def _text(value: Any, most: int, what: str) -> None:
    _check(isinstance(value, str) and 0 < len(value) <= most, what)


class SourceMark:
    """The data mark one request's answers must carry (``source_mark_allowed``): the first
    answer studio accepts for the request sets it, unless the run already recorded it."""

    def __init__(
        self,
        profile: Profile,
        pinned: DataMark | None = None,
        *,
        name: str = SOURCE_NAME,
    ) -> None:
        if profile not in ("development", "production"):
            raise ValueError("Name the studio's profile: development or production.")
        self.name = name
        self.profile: Profile = profile
        self.pinned: DataMark | None = pinned

    def accept(self, answered: Any, case: bool) -> None:
        _check(isinstance(answered, SourceAnswered), "answered_by")
        _text(answered.name, 200, "source_name")
        _check(answered.name == self.name, "source_name")
        _text(answered.version, 200, "source_version")
        seen = answered.data
        _check(seen in ("synthetic", "live"), "data_mark")
        _check(not case or seen == "synthetic", "data_mark")
        _check(source_mark_allowed(self.profile, self.pinned, seen), "data_mark")
        self.pinned = seen


def _check_read(read: str, output: Mapping[str, Any]) -> None:
    _check(set(output) == {"data", "as_of"}, "read_shape")
    as_of = output["as_of"]
    _check(isinstance(as_of, str), "as_of")
    try:
        _check(datetime.fromisoformat(as_of).tzinfo is not None, "as_of")
    except ValueError:
        raise Unchecked("as_of") from None
    adapter = READS[read].output
    _check(adapter is not None, "read_shape")
    try:
        assert adapter is not None
        adapter.validate_json(json.dumps(output["data"]))
    except ValueError:
        raise Unchecked("read_data") from None


def _check_summary(output: Mapping[str, Any]) -> None:
    _check(set(output) == {"sentences"}, "summary_shape")
    sentences = output["sentences"]
    _check(isinstance(sentences, list) and len(sentences) <= 64, "summary_shape")
    for sentence in sentences:
        _check(isinstance(sentence, Mapping), "summary_sentence")
        _check(set(sentence) == {"text", "finding"}, "summary_sentence")
        _text(sentence["text"], 500, "summary_sentence")
        _text(sentence["finding"], 200, "summary_sentence")


def checked_extraction(
    inputs: Mapping[str, Any], output: Mapping[str, Any], max_output_bytes: int
) -> Extraction:
    """Lane 9I's ``Extraction.from_wire``, then studio's own check against what it asked for:
    only pinned files, each read file at its pinned digest, a value only in a read file, and
    the approved prompt."""
    try:
        extraction = Extraction.from_wire(output, max_output_bytes=max_output_bytes)
    except Exception:
        raise Unchecked("extraction_wire") from None
    pinned = inputs.get("pinned")
    _check(isinstance(pinned, Mapping), "extract_pinned")
    assert isinstance(pinned, Mapping)
    _check(served_as_approved(extraction.prompt_digest), "prompt_digest")
    read = set()
    for finding in extraction.files:
        _check(finding.attachment_id in pinned, "extract_file_unpinned")
        expected = pinned[finding.attachment_id]
        if finding.reason is None:
            _check(expected is None or finding.bytes_digest == expected, "extract_file_digest")
            read.add(finding.attachment_id)
    for value in extraction.values:
        _check(value.location.attachment_id in read, "where_unread")
    return extraction


def check_answer(call: BrokerCall, answer: Any, kind: Kind, mark: SourceMark) -> None:
    """Raise ``Unchecked`` unless ``answer`` is one studio may use for ``call``."""
    _check(isinstance(answer, BrokerAnswer), "answer")
    _check(answer.status in STATUSES, "status")
    _check(answer.reason_code is None or answer.reason_code in REASON_CODES, "reason_code")
    observation = answer.observation
    _check(isinstance(observation, Observation), "observation")
    answered = observation.answered_by
    case = call.binding.run_kind == "case"
    if answer.status != "ok":
        _check(answer.output is None and observation.output_digest is None, "output")
        if answered is not None:
            if kind == "read" or (kind == "extract" and isinstance(answered, SourceAnswered)):
                # An extraction that failed at the source names the source (lane 7D's dispatch).
                mark.accept(answered, case)
            else:
                _check(isinstance(answered, ModelAnswered), "answered_by")
        return
    output = answer.output
    _check(isinstance(output, Mapping), "output")
    assert output is not None
    _check(_size(output) <= call.limits.max_output_bytes, "output_size")
    _check(observation.output_digest == digest(dict(output)), "output_digest")
    if kind == "read":
        mark.accept(answered, case)
        read = call.operation.id.removeprefix("source:")
        _check_read(read, output)
        if read == contract.REQUEST and "edition" in call.inputs:
            _check(output["data"]["edition"] == call.inputs["edition"], "edition")
        return
    _check(isinstance(answered, ModelAnswered), "answered_by")
    _text(answered.requested, 200, "model_name")
    _text(answered.served, 200, "model_name")
    _check(answered.requested == answered.served, "model_name")
    if kind == "summarise":
        _check(answered.prompt_digest == digest(pack.SUMMARY_PROMPT), "prompt_digest")
        _check_summary(output)
        return
    _check(served_as_approved(answered.prompt_digest), "prompt_digest")
    extraction = checked_extraction(call.inputs, output, call.limits.max_output_bytes)
    _check(
        extraction.status == "ok"
        and extraction.requested_model == answered.requested
        and extraction.served_model == answered.served,
        "extraction_identity",
    )
    if extraction.source is not None:
        seen: DataMark = "synthetic" if extraction.source.synthetic else "live"
        mark.accept(SourceAnswered(extraction.source.source, extraction.source.version, seen), case)


def check_pricing_answer(
    call: BrokerCall,
    answer: BrokerAnswer,
    *,
    profile: Profile,
    mark: DataMark | None,
    source_name: str | None,
    remote: bool,
    direct: bool,
) -> None:
    """Recheck a fresh or persisted reply, including an in-process fixture answer."""
    observation = answer.observation
    counts = (observation.input_tokens, observation.output_tokens)
    _check(all(type(v) is int and v >= 0 for v in counts), "tokens")
    _check(sum(counts) <= call.limits.max_model_tokens, "tokens")
    for stamp in (observation.started_at, observation.ended_at):
        _check(datetime.fromisoformat(stamp).tzinfo is not None, "timestamp")
    by = observation.answered_by
    if not remote and source_name is None and isinstance(by, SourceAnswered):
        source_name = by.name
    expected = SourceMark(profile, mark, name=source_name or SOURCE_NAME)
    kind = canonical(call.operation)
    if direct or kind is None:
        _check(not remote and call.operation.id == pack.EXTRACT, "operation")
        if answer.status != "ok":
            check_answer(call, answer, "extract", expected)
            return
        output = answer.output
        _check(isinstance(output, Mapping), "output")
        assert output is not None
        _check(_size(output) <= call.limits.max_output_bytes, "output_size")
        _check(digest(dict(output)) == observation.output_digest, "output_digest")
        if direct:
            # A manifest containing only unread files has source proof and no
            # model response. Every proposal, if present, requires both proofs.
            extracted = Extraction.from_wire(output, max_output_bytes=call.limits.max_output_bytes)
            _check(extracted.status == "ok" and extracted.source is not None, "extraction")
            if not extracted.requested_model:
                _check(not extracted.values and all(f.reason for f in extracted.files), "unread")
                _check(
                    all(f.attachment_id in call.inputs["pinned"] for f in extracted.files), "files"
                )
                expected.accept(by, False)
                return
            check_answer(call, answer, "extract", expected)
            return
        _check(call.operation == model_operation(pack.EXTRACT), "operation")
        _check(
            by
            == ModelAnswered(pack.SCRIPTED_MODEL, pack.SCRIPTED_MODEL, digest(pack.EXTRACT_PROMPT)),
            "model",
        )
        _check(set(output) == {"lines", "files"}, "extraction")
        return
    check_answer(call, answer, kind, expected)


class RemotePricingBroker:
    """``pipeline.Calls``'s broker with the broker service behind it, for one request."""

    def __init__(
        self,
        broker: BrokerClient,
        *,
        profile: Profile,
        pinned_mark: DataMark | None = None,
        clock: Callable[[], str] = _now,
        on_unchecked: Callable[[str, str], None] | None = None,
    ) -> None:
        self._broker = broker
        self.mark = SourceMark(profile, pinned_mark)
        self._clock = clock
        self._on_unchecked = on_unchecked

    def _local(
        self, status: Literal["refused", "malformed", "unavailable"], reason: str
    ) -> BrokerAnswer:
        now = self._clock()
        return BrokerAnswer(status, Observation(None, now, now, None), reason_code=reason)

    def invoke(self, call: BrokerCall) -> BrokerAnswer:
        kind = canonical(call.operation)
        if kind is None:
            # Nothing is sent for a reference studio does not send through the service.
            return self._local("refused", "operation_unknown")
        try:
            if digest(dict(call.inputs)) != call.binding.inputs_digest:
                return self._local("refused", "input_invalid")
        except (ValueError, TypeError, RecursionError):
            return self._local("refused", "input_invalid")
        try:
            answer = self._broker.invoke(call)
        except Exception:
            # A lost connection or an answer that did not decode (4.4): Calls retries it.
            return self._local("unavailable", "broker_unavailable")
        try:
            check_answer(call, answer, kind, self.mark)
        except (Unchecked, TypeError, ValueError, KeyError, AttributeError) as failed:
            if self._on_unchecked is not None:
                self._on_unchecked(
                    call.operation.id, str(failed) if isinstance(failed, Unchecked) else "answer"
                )
            return self._local("malformed", "output_malformed")
        return answer


class RemoteExtractor(CallsExtractor):
    """Lane 9I's extraction as one of the run's own calls, at ``EXTRACT_REF``, for a release
    whose type pins that digest (``attachment_operations.release_allows``). Its inputs are
    those of ``AttachmentBroker.extract``: the request, its edition, its notes, and each
    attachment ID with the digest the run's contract read listed for it."""

    def bind(self, calls: Calls) -> Extractor:
        from .real import extraction_lines

        def extract(
            request_id: str, edition: str | None, facts: Facts, notes: list[str]
        ) -> dict[str, Any] | None:
            if not facts.attachments:
                return None
            inputs: dict[str, Any] = {
                "request_id": request_id,
                "notes": str(facts.request.get("notes") or ""),
                "pinned": {
                    entry["attachment_id"]: entry.get("bytes_digest") for entry in facts.attachments
                },
            }
            if edition:
                inputs["edition"] = edition
            answer = calls.call("extract", EXTRACT_REF, inputs)
            if answer.status != "ok":
                return extraction_lines(Extraction(answer.status), notes)
            limit = calls.limits_for(EXTRACT_REF).max_output_bytes
            return extraction_lines(checked_extraction(inputs, answer.output or {}, limit), notes)

        return extract


# Downloads (``admission.download_through_broker``).


def recorded_mark(run: Mapping[str, Any]) -> DataMark | None:
    """The data mark a run was admitted with, as recorded: its own (``source_mark``), or for a
    run admitted before it was kept, the one every source receipt of the run names. ``None``
    when neither is recorded or the receipts disagree; nothing is guessed."""
    own = run.get("source_mark")
    if own in ("synthetic", "live"):
        return own  # type: ignore[no-any-return]
    seen = {
        (receipt.get("answered_by") or {}).get("data")
        for receipt in run.get("receipts") or []
        if receipt.get("source") is not None
    }
    if len(seen) == 1 and next(iter(seen)) in ("synthetic", "live"):
        return next(iter(seen))
    return None


def check_download(answer: BrokerAnswer, run: Mapping[str, Any], profile: Profile) -> None:
    """Studio's own check of a download answer before any byte is decoded: within lane 9I's
    bound, its output digest the one its observation names, answered by the source named
    ``pricing`` with the mark the run was admitted with. A run with no recorded mark is
    refused. Raises ``Unchecked``."""
    output = answer.output
    _check(isinstance(output, Mapping), "output")
    assert isinstance(output, Mapping)
    _check(_size(output) <= download_encoded_limit(FILE_LIMIT), "download_size")
    _check(answer.observation.output_digest == digest(dict(output)), "output_digest")
    pinned = recorded_mark(run)
    _check(pinned is not None, "mark_unrecorded")
    SourceMark(profile, pinned).accept(answer.observation.answered_by, case=False)


def pinned_file(file: Download, pin: Any, name: str) -> Download:
    """The decoded file as the reader receives it: only when its bytes are the pinned size and
    SHA-256 and its media type the pinned one, and always under the name pinned at admission,
    never one an answer offers. Raises ``Unchecked``."""
    data = file.data
    _check(isinstance(data, bytes) and len(data) == pin.size, "download_size")
    _check(file.media_type == pin.media_type, "download_media_type")
    _check(hashlib.sha256(data).hexdigest() == pin.bytes_digest, "download_digest")
    return Download(name, data, pin.media_type, file.observation)


def pinned_operations(release: Mapping[str, Any]) -> Mapping[str, str]:
    """The model operations a release's certified type pins, by ID and digest: what the type
    version it pins says (``pack.document``), and version 2's when the release names none."""
    return release.get("operations") or pack.OPERATION_DIGESTS


def remote_admitter(
    s: Any,
    service: BrokerClient,
    *,
    profile: Profile,
    still_active: Callable[[Any, str, str], bool] | None = None,
) -> Any:
    """Version 2's admitter with the broker service behind every read, model call and file, and
    no pricing source or model in studio. ``service`` is ``broker.remote.RemoteBroker``.

    A release extracts through the service only when its certified type pins ``EXTRACT_REF``'s
    digest (``release_allows``). A release pinning version 2's in-process extraction runs
    without extraction here, which leaves its AI-assisted checks not verified."""
    from workflow_studio_sdk.logic_contract import LogicPin

    from ..broker.attachment_operations import release_allows
    from . import real
    from .admission import Parts, PricingAdmitter

    def parts(team: str, actor: str, release: dict[str, Any]) -> Parts:
        pin = LogicPin.model_validate(release["guideline"])
        check = real.checker(s, team, actor, pin, workflow_id=release["workflow_id"])
        nodes = release.get("nodes", ())
        extract = "extract" in nodes and release_allows(pinned_operations(release), EXTRACT_REF)
        return (RemoteExtractor() if extract else None, check, "summarise" in nodes)

    return PricingAdmitter(
        s, None, parts_for=parts, still_active=still_active, service=service, profile=profile
    )
