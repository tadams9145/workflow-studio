"""One version 2 run, step by step, through the broker (``06-SPECS.md`` section 8).

Every broker call saves an intent before its first attempt and one receipt naming the attempt
that answered; a receipt that no intent binds is refused. A source read that fails after
admission holds the run as "waiting for the source". A model that refuses, times out or
answers out of shape leaves a note, and the run goes to review without that part.
"""

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal

from ..broker.pricing_source import restricted_attachment
from ..contracts import Denied, digest
from ..interfaces.broker import (
    Binding,
    BrokerAnswer,
    BrokerCall,
    BrokerClient,
    CallLimits,
    Intent,
    OperationRef,
    Receipt,
    receipt_bound,
)
from . import pack, packet
from . import source as contract
from .broker import model_operation, source_operation
from .operations import MAX_ATTEMPTS, Invoke, Operations
from .operations import RETRIED as RETRIED
from .rules import Evaluation, Facts, evaluate

RunKind = Literal["real", "case"]
_LIMITS = {
    "read": CallLimits(20, 1024 * 1024, 0),
    "generate": CallLimits(90, 1024 * 1024, 8000),
    pack.EXTRACT: CallLimits(150, 5 * 1024 * 1024, 8000),
}


class SourceHeld(Exception):
    def __init__(self, read: str, status: str):
        self.read = read
        self.status = status
        super().__init__(f"{read}:{status}")


@dataclass
class Calls:
    """The calls of one run, with their intents and receipts."""

    broker: BrokerClient
    workspace: str
    run_id: str
    run_kind: RunKind
    receipts: list[dict[str, Any]] = field(default_factory=list)
    _count: int = 0
    # A real run records when each call was answered; case runs keep their recorded shape.
    clock: Callable[[], str] | None = None
    journal: Operations | None = None

    @staticmethod
    def limits_for(operation: OperationRef) -> CallLimits:
        """The limits a call of this operation is made with."""
        if operation.effect not in ("read", "generate"):
            raise Denied("write_effect_refused", "Pricing only reads sources and drafts.", 409)
        return _LIMITS.get(operation.id, _LIMITS[operation.effect])

    def call(
        self,
        step: str,
        operation: OperationRef,
        inputs: Mapping[str, Any],
        *,
        direct: Invoke | None = None,
    ) -> BrokerAnswer:
        if self.journal is not None:
            if (self.workspace, self.run_id, self.run_kind) != (
                self.journal.workspace,
                self.journal.run_id,
                "real",
            ):
                raise Denied("receipt_unbound", "These calls belong to another run.", 409)
            answer, receipt_record = self.journal.call(
                step,
                operation,
                inputs,
                self.limits_for(operation),
                direct or self.broker.invoke,
                direct=direct is not None,
            )
            self.receipts.append(receipt_record)
            return answer
        # Isolated case runs and standalone broker probes have no durable Studio store.
        self._count += 1
        call_id = f"{self.run_id}:{step}:{self._count}"
        inputs_digest = digest(dict(inputs))
        intent = Intent(
            operation,
            Binding(self.workspace, self.run_id, step, call_id, 1, inputs_digest, self.run_kind),
        )
        limits = self.limits_for(operation)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            binding = Binding(
                self.workspace, self.run_id, step, call_id, attempt, inputs_digest, self.run_kind
            )
            answer = (direct or self.broker.invoke)(
                BrokerCall(operation, dict(inputs), binding, limits)
            )
            receipt = Receipt(operation, binding, answer.status, answer.observation)
            if not receipt_bound(receipt, intent):
                raise Denied("receipt_unbound", "A broker answer had no saved intent.", 409)
            if answer.status not in RETRIED or attempt == MAX_ATTEMPTS:
                break
        answered = answer.observation.answered_by
        source = None
        if operation.effect == "read" and answer.status == "ok":
            output = answer.output or {}
            source = {
                "step": step,
                "as_of": output["as_of"],
                "digest": digest({"source": answered.__dict__, "data": output["data"]}),
            }
        record: dict[str, Any] = {
            "operation": operation.id,
            "call_id": call_id,
            "attempt": attempt,
            "status": answer.status,
            "output_digest": answer.observation.output_digest,
            "answered_by": None if answered is None else answered.__dict__,
            "source": source,
        }
        if self.clock is not None:
            record.update(step=step, at=self.clock())
        self.receipts.append(record)
        return answer


@dataclass(frozen=True)
class Admission:
    """Reads 2, 14 and 9, made at admission and carried into the run."""

    request: dict[str, Any]
    raiser: dict[str, Any]
    agreement: dict[str, Any]
    as_of: str
    request_id: str
    proof: str

    def verify(self, calls: Calls, request_id: str, edition: str | None) -> None:
        if (
            self.request_id != request_id
            or edition not in (None, self.request.get("edition"))
            or self.proof
            != _admission_proof(
                calls, request_id, self.request, self.raiser, self.agreement, self.as_of
            )
        ):
            raise Denied("receipt_unbound", "The admitted request does not match this review.", 409)


def _admission_proof(
    calls: Calls,
    request_id: str,
    request: Any,
    raiser: Any,
    agreement: Any,
    as_of: str,
) -> str:
    return contract.admission_proof(
        calls.workspace,
        calls.run_id,
        calls.run_kind,
        request_id,
        {"request": request, "raiser": raiser, "agreement": agreement, "as_of": as_of},
        calls.receipts,
    )


def _read(calls: Calls, step: str, read: str, **params: str) -> tuple[Any, str]:
    answer = calls.call(step, source_operation(read), params)
    if answer.status != "ok":
        raise SourceHeld(read, answer.status)
    assert answer.output is not None
    return answer.output["data"], answer.output["as_of"]


def admission_reads(calls: Calls, request_id: str, edition: str | None = None) -> Admission:
    key = {"request_id": request_id, **({"edition": edition} if edition else {})}
    request, as_of = _read(calls, "admission", contract.REQUEST, **key)
    if edition is not None and request.get("edition") != edition:
        raise SourceHeld(contract.REQUEST, "malformed")
    raiser, _ = _read(calls, "admission", contract.RAISER, raiser_id=request["raiser_id"])
    agreement, _ = _read(
        calls, "admission", contract.AGREEMENT, agreement_id=request["agreement_id"]
    )
    proof = _admission_proof(calls, request_id, request, raiser, agreement, as_of)
    return Admission(request, raiser, agreement, as_of, request_id, proof)


def read_facts(
    calls: Calls, request_id: str, admitted: Admission, edition: str | None = None
) -> Facts:
    key = {"request_id": request_id, **({"edition": edition} if edition else {})}
    agreement_key = {
        "agreement_id": admitted.request["agreement_id"],
        **({"edition": edition} if edition else {}),
    }
    lines, _ = _read(calls, "read-request", contract.LINES, **key)
    attachments, _ = _read(calls, "read-request", contract.ATTACHMENTS, **key)
    prices, _ = _read(calls, "read-context", contract.PRICES, **agreement_key)
    rates, _ = _read(
        calls, "read-context", contract.MACHINE_RATES, region=admitted.agreement["region"]
    )
    changes, _ = _read(calls, "read-context", contract.OPEN_CHANGES, **agreement_key)
    levels, _ = _read(calls, "read-context", contract.APPROVAL_LEVELS)
    return Facts(
        request=admitted.request,
        raiser=admitted.raiser,
        agreement=admitted.agreement,
        lines=lines,
        attachments=attachments,
        prices={row["item"]: row for row in prices},
        rates={row["item"]: row for row in rates},
        open_changes=changes,
        approval_levels=levels,
    )


@dataclass(frozen=True)
class RunResult:
    status: Literal["in_review", "held"]
    facts: Facts | None
    evaluation: Evaluation | None
    packet: dict[str, Any] | None
    receipts: list[dict[str, Any]]
    held_on: str | None = None
    source_evidence: dict[str, Any] | None = None


@dataclass(frozen=True)
class Snapshot:
    facts: Facts
    edition: str | None
    evidence: dict[str, Any]
    facts_digest: str

    def verify(self, edition: str | None) -> None:
        if (
            self.facts_digest != digest(asdict(self.facts))
            or self.facts.request["edition"] != self.edition
            or edition not in (None, self.edition)
        ):
            raise Denied("receipt_unbound", "The verified pricing snapshot changed.", 409)


def read_snapshot(
    calls: Calls, request_id: str, edition: str | None, admitted: Admission | None = None
) -> Snapshot:
    if admitted is None:
        first = calls.journal.initial_edition if calls.journal is not None else edition
        admitted = admission_reads(calls, request_id, first)
    admitted.verify(calls, request_id, edition)
    edition = admitted.request["edition"]
    facts = read_facts(calls, request_id, admitted, edition)
    sources = {r["operation"]: r["source"] for r in calls.receipts if r.get("source")}
    wanted = {source_operation(name).id: step for name, step in contract.SNAPSHOT_READS.items()}
    if (
        len(calls.receipts) != len(wanted)
        or {key: value["step"] for key, value in sources.items()} != wanted
    ):
        raise Denied("receipt_unbound", "The pricing source evidence is incomplete.", 409)
    times = [datetime.fromisoformat(value["as_of"]) for value in sources.values()]
    bindings = {
        key: {"step": value["step"], "digest": value["digest"]} for key, value in sources.items()
    }
    return Snapshot(
        facts,
        edition,
        {
            "as_of": min(times).isoformat(),
            "latest": max(times).isoformat(),
            "bindings": bindings,
            "digest": digest(bindings),
        },
        digest(asdict(facts)),
    )


def _extract(
    calls: Calls, request_id: str, edition: str | None, facts: Facts, notes: list[str]
) -> dict[str, Any] | None:
    readable = []
    for entry in facts.attachments:
        if restricted_attachment(entry.get("document_type"), entry.get("restricted")):
            notes.append(f"Attachment {entry['name']} was not read: it is restricted.")
        else:
            readable.append(entry["attachment_id"])
    if not readable:
        return None
    inputs: dict[str, Any] = {
        "request_id": request_id,
        "attachment_ids": readable,
        "items": [line["item"] for line in facts.lines],
    }
    if edition:
        inputs["edition"] = edition
    answer = calls.call("extract", model_operation(pack.EXTRACT), inputs)
    if answer.status == "refused":
        notes.append("The model declined to read the documents. Document prices are not verified.")
        return None
    if answer.status == "malformed":
        notes.append("The model's answer did not fit. Document prices are not verified.")
        return None
    if answer.status != "ok":
        notes.append("The model was not available. Document prices are not verified.")
        return None
    assert answer.output is not None
    names = {entry["attachment_id"]: entry["name"] for entry in facts.attachments}
    for file in answer.output.get("files", []):
        if not file.get("read"):
            name = names.get(file["attachment_id"], file["attachment_id"])
            notes.append(f"Attachment {name} was not read: {file.get('reason', 'unknown')}.")
    return dict(answer.output)


def _summarise(
    calls: Calls, evaluation: Evaluation, notes: list[str]
) -> list[dict[str, str]] | None:
    findings = [{"id": f.rule_id, "label": f.label} for f in evaluation.findings]
    answer = calls.call("summarise", model_operation(pack.SUMMARY), {"findings": findings})
    if answer.status != "ok":
        notes.append("No AI draft: the model did not give a usable summary.")
        return None
    assert answer.output is not None
    known = {f.rule_id for f in evaluation.findings}
    sentences = answer.output.get("sentences", [])
    # Each sentence is tied to a finding (SE-15). A sentence tied to nothing is not shown.
    if not all(isinstance(s, dict) and s.get("finding") in known for s in sentences):
        notes.append("No AI draft: the summary was not tied to the findings.")
        return None
    return [{"text": str(s["text"]), "finding": str(s["finding"])} for s in sentences]


Extractor = Callable[[str, "str | None", Facts, list[str]], "dict[str, Any] | None"]
Checker = Callable[[Facts, "dict[str, Any] | None"], Evaluation]


class CallsExtractor:
    """An extractor whose model call is one of the run's own calls: ``run_review`` binds it to
    the run's ``Calls`` first, so the call has its intent and receipt like every other."""

    def bind(self, calls: "Calls") -> Extractor:
        raise NotImplementedError


# A checker refuses with this code when the guideline version it is pinned to is not approved.
GUIDELINE_UNAPPROVED = "rule_unapproved"


def run_review(
    calls: Calls,
    request_id: str,
    *,
    admitted: Admission | None = None,
    edition: str | None = None,
    extract: bool = True,
    summarise: bool = True,
    extractor: "Extractor | CallsExtractor | None" = None,
    checker: Checker | None = None,
    snapshot: Snapshot | None = None,
    model_budget_unverified: bool = False,
    type_version: int = pack.VERSION,
) -> RunResult:
    try:
        snapshot = snapshot or read_snapshot(calls, request_id, edition, admitted)
    except SourceHeld as held:
        return RunResult("held", None, None, None, calls.receipts, held.read)
    snapshot.verify(edition)
    facts, edition = snapshot.facts, snapshot.edition
    if calls.journal is not None:
        calls.journal.bind_evidence(request_id, edition, snapshot.evidence, calls.receipts)
    notes: list[str] = []
    if model_budget_unverified:
        extract = summarise = False
        notes.append(
            "No AI draft or extraction: the model budget remaining for this run could not be verified."
        )
    extraction = None
    if extract:
        if isinstance(extractor, CallsExtractor):
            extractor = extractor.bind(calls)
        extraction = (extractor or _local_extractor(calls))(request_id, edition, facts, notes)
    try:
        evaluation = (checker or _local_checker)(facts, extraction)
    except Denied as error:
        if error.code != GUIDELINE_UNAPPROVED:
            raise
        return RunResult("held", facts, None, None, calls.receipts, "guideline_unapproved")
    draft = _summarise(calls, evaluation, notes) if summarise else None
    if any(r.get("limit") for r in calls.receipts):
        notes.append("The model budget did not allow all AI steps to run.")
    built = packet.build(
        request_id=request_id,
        facts=facts,
        evaluation=evaluation,
        extraction=extraction,
        draft=draft,
        notes=notes,
        as_of=snapshot.evidence["as_of"],
        receipts=calls.receipts,
        source_digest=snapshot.evidence["digest"],
        type_version=type_version,
    )
    return RunResult(
        "in_review", facts, evaluation, built, calls.receipts, source_evidence=snapshot.evidence
    )


class LocalExtractor(CallsExtractor):
    """The fixture operation uses the same run and budget as the summary."""

    def bind(self, calls: Calls) -> Extractor:
        return _local_extractor(calls)


def _local_extractor(calls: Calls) -> Extractor:
    def extract(
        request_id: str, edition: str | None, facts: Facts, notes: list[str]
    ) -> dict[str, Any] | None:
        return _extract(calls, request_id, edition, facts, notes)

    return extract


def _local_checker(facts: Facts, extraction: dict[str, Any] | None) -> Evaluation:
    return evaluate(facts, extraction=extraction)
