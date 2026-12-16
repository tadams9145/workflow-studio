"""Signed pricing operation records. Only the owner of the work can advance them.

Each evidence generation has at most nine source slots and two model slots. A slot
has one intent, at most three reservations (including lost replies), and one final
receipt. Only the private, unfinished generation needs the validated outputs for
recovery. Never put request content, document text or bytes in accounting records.
"""

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any

from ..broker.attachment_operations import EXTRACT_REF, Profile
from ..broker.wire import answer_from_json
from ..contracts import Denied, digest
from ..interfaces.broker import (
    Binding,
    BrokerAnswer,
    BrokerCall,
    CallLimits,
    DataMark,
    Intent,
    Observation,
    OperationRef,
    Receipt,
    SourceAnswered,
    Status,
    receipt_bound,
)
from ..interfaces.limits import LIMITS
from . import pack, source
from .broker import SOURCE_PREFIX, model_operation, source_operation

JOURNAL = "pricing_v2_operations"
OUTPUTS = "pricing_v2_operation_output"
HISTORY = "pricing_v2_operation_history"
MAX_ATTEMPTS = 3
RETRIED = frozenset({"unavailable", "timeout", "limited"})
Invoke = Callable[[BrokerCall], BrokerAnswer]
Guard = Callable[[], None]


class EvidenceExpired(Exception):
    """Restart the snapshot after the source backoff, on the original reservation."""


class Revoked(Exception):
    """The caller or release no longer qualifies for this work."""


def _require(valid: bool) -> None:
    if not valid:
        raise Denied("receipt_unbound", "The pricing evidence does not match this work.", 409)


def _check_owner(studio: Any, guard: Guard) -> None:
    if not studio.store.lease.held:
        raise Denied("not_writer", "The worker no longer holds the writer lease.", 503)
    guard()


def _usage(s: Any, team: str, run_id: str, day: str) -> tuple[dict[str, int], dict[str, int]]:
    run = s.get("model_use", run_id, team, required=False) or {"calls": 0, "tokens": 0}
    daily = s.get("model_use_day", day, "_deployment", required=False) or {"tokens": 0}
    for count in (run["calls"], run["tokens"], daily["tokens"]):
        _require(type(count) is int and count >= 0)
    return run, daily


def _reserve(s: Any, call: BrokerCall, day: str) -> str | None:
    """Reserve the full token ceiling and one call in the same write as the attempt."""
    team, run_id = call.binding.workspace, call.binding.run_id
    run, daily = _usage(s, team, run_id, day)
    tokens = call.limits.max_model_tokens
    for limit, total in (
        ("model_calls_per_run", run["calls"] + 1),
        ("model_tokens_per_run", run["tokens"] + tokens),
        ("model_tokens_per_day", daily["tokens"] + tokens),
    ):
        if total > s.broker_client.limits[limit]:
            if limit == "model_tokens_per_day":
                s.broker_client.broker.log.alert("model_budget_spent", None)
            return LIMITS[limit].code
    s.put("model_use", run_id, team, {"calls": run["calls"] + 1, "tokens": run["tokens"] + tokens})
    s.put("model_use_day", day, "_deployment", {"tokens": daily["tokens"] + tokens})
    return None


def _reconcile(s: Any, call: BrokerCall, day: str, answer: BrokerAnswer, *, direct: bool) -> None:
    # These adapters can report no usage. Keep the full charge for an unmetered
    # result, a lost response or a failed call. Never release another day's credit.
    used = answer.observation.input_tokens + answer.observation.output_tokens
    # Only a validated native extraction can prove that all attachments
    # were unreadable and the model was never called. Keep the source receipt.
    source_only = (
        direct
        and call.operation.id == pack.EXTRACT
        and isinstance(answer.observation.answered_by, SourceAnswered)
        and used == 0
    )
    if answer.status != "ok" or (not used and not source_only):
        return
    refund = call.limits.max_model_tokens - used
    team, run_id = call.binding.workspace, call.binding.run_id
    run, daily = _usage(s, team, run_id, day)
    _require(run["calls"] > 0 and 0 <= refund <= min(run["tokens"], daily["tokens"]))
    s.put(
        "model_use",
        run_id,
        team,
        {"calls": run["calls"] - int(source_only), "tokens": run["tokens"] - refund},
    )
    s.put("model_use_day", day, "_deployment", {"tokens": daily["tokens"] - refund})


def _failure(status: Status, at: str, reason: str | None = None) -> BrokerAnswer:
    return BrokerAnswer(status, Observation(None, at, at, None), reason_code=reason)


def _receipt(
    intent: Intent,
    binding: Binding,
    answer: BrokerAnswer,
    at: str,
    generation: int,
    edition: str | None,
    evidence: str | None,
    limit: str | None,
    direct: bool,
) -> dict[str, Any]:
    receipt = Receipt(intent.operation, binding, answer.status, answer.observation)
    _require(receipt_bound(receipt, intent))
    answered = answer.observation.answered_by
    observed = None
    if intent.operation.effect == "read" and answer.status == "ok":
        assert isinstance(answered, SourceAnswered) and answer.output is not None
        observed = {
            "step": binding.step_id,
            "as_of": answer.output["as_of"],
            "digest": digest({"source": asdict(answered), "data": answer.output["data"]}),
        }
    return {
        # A native adapter receipt must not claim a broker service dispatch. The
        # release-pinned operation reference stays identical to the saved intent.
        "operation": ("direct:" if direct else "") + intent.operation.id,
        "operation_ref": asdict(intent.operation),
        "operation_digest": intent.operation.digest,
        "binding": asdict(binding),
        "call_id": binding.call_id,
        "attempt": binding.attempt,
        "step": binding.step_id,
        "generation": generation,
        "edition": edition,
        "evidence_digest": evidence,
        "at": at,
        "status": answer.status,
        "reason_code": answer.reason_code,
        "limit": limit,
        "observation": asdict(answer.observation),
        "output_digest": answer.observation.output_digest,
        "answered_by": asdict(answered) if answered else None,
        "source": observed,
    }


def receipt_proof(run: Mapping[str, Any]) -> str:
    """Seal the complete receipt list to the run. Watermarks can advance on an
    unchanged reread without replacing the packet's original generation."""
    return digest(
        [
            run["id"],
            run["request_id"],
            run["edition"],
            run["resubmission"],
            run["division"],
            run["submitter"],
            run["raiser_directory_id"],
            run["release"],
            run.get("source_mark"),
            run["evidence_generation"],
            run["source_evidence"],
            run["receipts"],
            (run["packet"] or {}).get("digest"),
        ]
    )


_OLD_RECEIPT = {
    "operation",
    "call_id",
    "attempt",
    "status",
    "output_digest",
    "answered_by",
    "source",
    "step",
    "at",
}


def _legacy_receipts(run: Mapping[str, Any]) -> bool:
    """F13 counted rereads, including unchanged ones, before it had a ledger.

    Never infer a legacy run from a missing proof alone. Its old call IDs and
    receipt shape are distinct from every generation of journaled work.
    """
    generation = run.get("evidence_generation", 0)
    if (
        type(generation) is not int
        or generation < int("evidence_generation" in run)
        or "receipt_proof" in run
    ):
        return False
    receipts = run.get("receipts", [])
    if not receipts:
        return generation == 0 and run.get("status") in {"queued", "held"}
    first_id = receipts[0].get("call_id")
    if not isinstance(first_id, str):
        return False
    prefix = first_id.rsplit(":", 2)[0]
    if prefix != run["id"]:
        # A previous unchanged reread can retain a lower F13 counter or a
        # pre-scheduler UUID. Never accept a future or unrelated generation.
        refresh = prefix.removeprefix(run["id"] + ":refresh-")
        if refresh == prefix or not (
            re.fullmatch("[0-9a-f]{32}", refresh)
            or (re.fullmatch("[1-9][0-9]{0,15}", refresh) and int(refresh) <= generation)
        ):
            return False
    steps = {SOURCE_PREFIX + read: step for read, step in source.SNAPSHOT_READS.items()}
    steps.update({pack.EXTRACT: "extract", pack.SUMMARY: "summarise"})
    for index, record in enumerate(receipts, 1):
        if (
            set(record) != _OLD_RECEIPT
            or record["operation"] not in steps
            or record["step"] != steps[record["operation"]]
            or type(record["attempt"]) is not int
            or not 1 <= record["attempt"] <= MAX_ATTEMPTS
        ):
            return False
        # F13 started a separate counter after consuming its private reservation.
        call = f"{prefix}:{record['step']}:"
        if record["call_id"] != call + str(index) and not (
            prefix == run["id"]
            and index > len(source.ADMISSION_READS)
            and record["call_id"] == call + str(index - len(source.ADMISSION_READS))
        ):
            return False
    return True


def receipts_verified(run: Mapping[str, Any]) -> bool:
    if "receipt_proof" not in run:
        return _legacy_receipts(run)
    return "evidence_generation" in run and run["receipt_proof"] == receipt_proof(run)


def _verify_admission_data(
    workspace: str, reservation: dict[str, Any], *, unjournaled: bool
) -> tuple[DataMark, str]:
    """Verify the signed inputs before replacing the three admission reads."""
    try:
        run, data, receipts = (reservation[key] for key in ("run", "observations", "receipts"))
        fields = {*source.ADMISSION_READS, "as_of"}
        if not unjournaled:
            fields.update(("proof", "request_id"))
            _require(
                data["request_id"] == run["request_id"]
                and data["proof"]
                == source.admission_proof(
                    workspace, run["id"], "real", run["request_id"], data, receipts
                )
            )
        _require(
            set(data) == fields
            and len(receipts) == len(source.ADMISSION_READS)
            and run["status"] == "queued"
            and run["type_id"] == pack.TYPE_ID
            and run["version"]
            == (run["release"].get("type_pin") or {}).get("version", pack.VERSION)
            and run["edition"] == data["request"]["edition"]
            and run["resubmission"] == data["request"]["resubmission"]
            and run["raiser_directory_id"] == data["raiser"]["directory_id"]
            and run["division"] == data["agreement"]["division"]
            and data["as_of"] == receipts[0]["source"]["as_of"]
        )
        first = receipts[0]["answered_by"]
        mark, name = first["data"], first["name"]
        _require(mark in {"synthetic", "live"} and run.get("source_mark", mark) == mark)
        for index, read in enumerate(source.ADMISSION_READS, 1):
            record = receipts[index - 1]
            by = record["answered_by"]
            if unjournaled:
                _require(
                    set(record) == _OLD_RECEIPT
                    and record["call_id"] == f"{run['id']}:admission:{index}"
                    and type(record["attempt"]) is int
                    and 1 <= record["attempt"] <= MAX_ATTEMPTS
                )
            _require(
                record["operation"] == SOURCE_PREFIX + read
                and record["step"] == record["source"]["step"] == "admission"
                and record["status"] == "ok"
                and by["data"] == mark
                and by["name"] == name
                and digest({"source": by, "data": data[read]}) == record["source"]["digest"]
                and digest({"data": data[read], "as_of": record["source"]["as_of"]})
                == record["output_digest"]
            )
        return mark, name
    except (KeyError, IndexError, TypeError, ValueError):
        raise Denied("receipt_unbound", "The saved admission cannot be verified.", 409) from None


def _check_order(slots: dict[str, Any]) -> None:
    # A later intent cannot exist without every earlier receipt, including a
    # dispatch whose answer was lost. JSON object order has no meaning.
    order = [SOURCE_PREFIX + name for name in source.SNAPSHOT_READS]
    order.extend([pack.EXTRACT, pack.SUMMARY])
    saved = [name for name in order if name in slots]
    _require(len(saved) == len(slots))
    for index, name in enumerate(saved):
        _require(slots[name]["index"] == index)
        if index < len(saved) - 1:
            _require("receipt" in slots[name])
        if name.startswith(SOURCE_PREFIX):
            _require(name == order[index])


class Operations:
    """One worker's view of a private generation. Re-entry reloads the signed slots."""

    def __init__(
        self,
        studio: Any,
        workspace: str,
        run_id: str,
        request_id: str,
        release: dict[str, Any],
        submitter: str,
        guard: Guard,
        *,
        profile: Profile,
        remote: bool,
        edition: str | None = None,
        mark: DataMark | None = None,
        previous: dict[str, Any] | None = None,
        refresh: bool = False,
        admission_generation: int | None = None,
        reservation: dict[str, Any] | None = None,
        legacy: bool = False,
    ) -> None:
        self.s, self.workspace, self.run_id = studio, workspace, run_id
        self.request_id, self.guard = request_id, guard
        self.profile, self.remote = profile, remote
        self.models = release.get("operations") or pack.OPERATION_DIGESTS
        self.release_digest = digest(release)
        self.nodes = release.get("nodes", ())
        self.evidence: str | None = None
        self._inputs: dict[str, dict[str, Any]] = {}
        self._release = release
        self._row: dict[str, Any]
        self.known_budget = not legacy and previous is None and reservation is None
        identity = digest([workspace, run_id, request_id, release, submitter, profile, remote])
        base = digest(previous) if refresh else None
        with studio.lock, studio.store.write() as tx:
            _check_owner(studio, guard)
            row = studio.get(JOURNAL, run_id, workspace, required=False)
            if admission_generation is not None:
                self._bind_job(row, admission_generation, reservation)
            reread, source_name = None, None
            if row is None:
                # A pre-ledger review or private reservation has no provable
                # remaining model allowance, even after its first modern refresh.
                _require(self._spend() is None)
                _require(previous is None or _legacy_receipts(previous))
                generation = (
                    admission_generation or (previous or {}).get("evidence_generation", 0) + 1
                )
                first = generation
                if reservation is not None:
                    run = reservation["run"]
                    _require(
                        run["id"] == run_id
                        and run["request_id"] == request_id
                        and run["release"] == release
                        and run["submitter"] == submitter
                        and run["workflow_id"] == release["workflow_id"]
                        and ("source_mark" in run) == remote
                    )
                    mark, source_name = _verify_admission_data(
                        workspace, reservation, unjournaled=True
                    )
                    edition, reread = run["edition"], digest(reservation)
            else:
                _require(row["identity"] == identity and row["spend"] == self._spend())
                _require(edition is None or row["edition"] == edition)
                _require(mark is None or row["mark"] == mark)
                _require(type(row["generation"]) is int and row["generation"] > 0)
                _require(row["closed"] or row["base"] == base)
                _check_order(row["slots"])
                self.known_budget = row["known_budget"]
                first = row.get("first_generation", 1)
                generation = row["generation"] + 1
                if admission_generation is not None:
                    # The scheduler advances for a wait. An expired partial
                    # snapshot can also need a fresh generation on re-entry.
                    scheduled = row.get("admission_generation", row["generation"])
                    _require(admission_generation == scheduled + int(row["closed"]))
                if not row["closed"] and not self._fresh(row):
                    # Keep the edition, source and spend. Never combine old
                    # observations with later reads, even at the same edition.
                    self._row = row
                    if reservation is not None:
                        self.check_admission(reservation)
                        reread = digest(reservation)
                    edition, mark, source_name = row["edition"], row["mark"], row["source"]
                    close_generation(studio, workspace, run_id, row)
                    row = {**row, "closed": True}
            if row is None or row["closed"]:
                _require(previous is not None or row is None or admission_generation is not None)
                if row is not None:
                    tx.insert(HISTORY, f"{run_id}:{row['generation']}", workspace, row)
                row = {
                    "identity": identity,
                    "generation": generation,
                    "first_generation": first,
                    "admission_generation": admission_generation,
                    "revalidate": reread,
                    "base": base,
                    "spend": self._spend(),
                    "known_budget": self.known_budget,
                    "initial_edition": edition,
                    "edition": edition,
                    "mark": mark,
                    "source": source_name,
                    "slots": {},
                    "closed": False,
                }
                studio.put(JOURNAL, run_id, workspace, row)
            if previous and previous.get("evidence_generation"):
                _require(row["generation"] >= previous["evidence_generation"])
                if refresh:
                    _require(row["generation"] > previous["evidence_generation"])
            self._row = row
            self.generation: int = row["generation"]
            self.initial_edition: str | None = row["initial_edition"]
            self._inputs[source.REQUEST] = {"request_id": request_id}
            if self.initial_edition is not None:
                self._inputs[source.REQUEST]["edition"] = self.initial_edition

    def _bind_job(
        self,
        row: dict[str, Any] | None,
        generation: int,
        reservation: dict[str, Any] | None,
    ) -> None:
        """Mark the first journal write so losing the journal cannot reset attempts."""
        from . import scheduling

        execution = scheduling.current.get()
        _require(execution is not None and generation >= 1)
        assert execution is not None
        job = execution.verify()
        _require(job["run_id"] == self.run_id and job["generation"] + 1 == generation)
        if reservation is not None:
            _require(
                job["reservation"] == f"{self.request_id}#{reservation['run']['resubmission']}"
            )
        if job.get("journal_started"):
            _require(row is not None)
        else:
            self.s.put(
                scheduling.JOBS, execution.key, self.workspace, {**job, "journal_started": True}
            )

    def _fresh(self, row: dict[str, Any]) -> bool:
        return source.fresh(
            self.s,
            self._release,
            (
                slot["receipt"]["source"]["as_of"]
                for key, slot in row["slots"].items()
                if key.startswith(SOURCE_PREFIX) and slot.get("receipt", {}).get("status") == "ok"
            ),
        )

    def _require_fresh(self) -> None:
        if not self._fresh(self._row):
            raise EvidenceExpired

    @property
    def revalidating(self) -> bool:
        return self._row.get("revalidate") is not None

    @property
    def mark(self) -> DataMark | None:
        return self._row["mark"]  # type: ignore[no-any-return]

    def check_admission(self, reservation: dict[str, Any]) -> None:
        """Require the original three slots or an explicitly pinned replacement."""
        if self.revalidating:
            _require(self._row["revalidate"] == digest(reservation))
            return
        run = reservation["run"]
        slots = self._row["slots"]
        receipts = [
            slots.get(SOURCE_PREFIX + read, {}).get("receipt") for read in source.ADMISSION_READS
        ]
        _require(
            run["id"] == self.run_id
            and run["request_id"] == self.request_id
            and run["edition"] == self._row["edition"]
            and digest(run["release"]) == self.release_digest
            and (not self.remote or run.get("source_mark") == self.mark)
            and all(receipt and receipt["status"] == "ok" for receipt in receipts)
            and receipts == reservation["receipts"]
        )
        _verify_admission_data(self.workspace, reservation, unjournaled=False)

    def _spend(self) -> Any:
        return self.s.get("model_use", self.run_id, self.workspace, required=False)

    def _current(self) -> dict[str, Any]:
        _check_owner(self.s, self.guard)
        row = self.s.get(JOURNAL, self.run_id, self.workspace)
        _require(not row["closed"] and row == self._row)
        _require(row["spend"] == self._spend())
        return dict(row)

    def check_dispatch(self) -> None:
        """Recheck the owner immediately before each external operation."""
        with self.s.lock:
            self._current()
            if self.evidence is not None:
                self._require_fresh()

    def _save(self, row: dict[str, Any]) -> None:
        self.s.put(JOURNAL, self.run_id, self.workspace, row)
        self._row = row

    def _intent(self, step: str, op: OperationRef, inputs: Mapping[str, Any]) -> Intent:
        if op.effect == "read":
            read = op.id.removeprefix(SOURCE_PREFIX)
            _require(
                source.SNAPSHOT_READS.get(read) == step
                and op == source_operation(read)
                and self._inputs.get(read) == dict(inputs)
            )
        else:
            role = {pack.EXTRACT: "extract", pack.SUMMARY: "summarise"}.get(op.id)
            _require(
                op.effect == "generate"
                and role == step
                and step in self.nodes
                and op
                in (model_operation(pack.SUMMARY), model_operation(pack.EXTRACT), EXTRACT_REF)
                and self.models.get(op.id) == op.digest
                and self.evidence is not None
            )
        if op.id == pack.EXTRACT:
            _require(
                inputs.get("request_id") == self.request_id
                and self._row["edition"] is not None
                and inputs.get("edition") == self._row["edition"]
            )
        slot = [self.workspace, self.run_id, self.generation, step, op.id]
        binding = Binding(
            self.workspace,
            self.run_id,
            step,
            "call_" + digest(slot)[:32],
            1,
            digest(dict(inputs)),
            "real",
        )
        return Intent(op, binding)

    def _observe(self, call: BrokerCall, answer: BrokerAnswer) -> None:
        """Derive dependent read keys only from a checked answer, including on replay."""
        if answer.status != "ok" or call.operation.effect != "read":
            return
        assert answer.output is not None
        data = answer.output["data"]
        read = call.operation.id.removeprefix(SOURCE_PREFIX)
        if read == source.REQUEST:
            edition = data["edition"]
            _require(edition == self._row["edition"])
            request = {"request_id": self.request_id, "edition": edition}
            agreement = {"agreement_id": data["agreement_id"], "edition": edition}
            self._inputs.update(
                {
                    source.RAISER: {"raiser_id": data["raiser_id"]},
                    source.AGREEMENT: {"agreement_id": data["agreement_id"]},
                    source.LINES: request,
                    source.ATTACHMENTS: request,
                    source.PRICES: agreement,
                    source.OPEN_CHANGES: agreement,
                    source.APPROVAL_LEVELS: {},
                }
            )
        elif read == source.AGREEMENT:
            self._inputs[source.MACHINE_RATES] = {"region": data["region"]}

    def _check(self, call: BrokerCall, answer: BrokerAnswer, direct: bool) -> None:
        from .remote import check_pricing_answer

        check_pricing_answer(
            call,
            answer,
            profile=self.profile,
            mark=self._row["mark"],
            source_name=self._row["source"],
            remote=self.remote,
            direct=direct,
        )

    def _replay(
        self,
        call: BrokerCall,
        intent: Intent,
        slot: dict[str, Any],
        direct: bool,
    ) -> tuple[BrokerAnswer, dict[str, Any]]:
        from .remote import Unchecked

        record = slot["receipt"]
        try:
            output = None
            if record["status"] == "ok":
                output = self.s.get(OUTPUTS, call.binding.call_id, self.workspace)["output"]
            answer = answer_from_json(
                {
                    "status": record["status"],
                    "observation": record["observation"],
                    "reason_code": record["reason_code"],
                    "output": output,
                }
            )
            self._check(call, answer, direct)
            expected = _receipt(
                intent,
                call.binding,
                answer,
                record["at"],
                self.generation,
                self._row["edition"],
                self.evidence,
                slot.get("limit"),
                slot["direct"],
            )
            _require(record == expected)
            self._observe(call, answer)
        except (TypeError, ValueError, KeyError, Unchecked, source.SourceError):
            raise Denied(
                "receipt_unbound", "The saved pricing answer cannot be verified.", 409
            ) from None
        return answer, record

    def _complete(
        self,
        row: dict[str, Any],
        slot: dict[str, Any],
        intent: Intent,
        call: BrokerCall,
        answer: BrokerAnswer,
    ) -> tuple[BrokerAnswer, dict[str, Any]]:
        if answer.status == "ok":
            assert answer.output is not None
            if call.operation.effect == "read":
                by = answer.observation.answered_by
                assert isinstance(by, SourceAnswered)
                row["mark"], row["source"] = by.data, by.name
                if call.operation.id == "source:request":
                    row["edition"] = answer.output["data"]["edition"]
            self.s.put(
                OUTPUTS, call.binding.call_id, self.workspace, {"output": dict(answer.output)}
            )
        record = _receipt(
            intent,
            call.binding,
            answer,
            self.s.clock(),
            self.generation,
            row["edition"],
            self.evidence,
            slot.get("limit"),
            slot["direct"],
        )
        slot["receipt"] = record
        self._save(row)
        self._observe(call, answer)
        return answer, record

    def call(
        self,
        step: str,
        operation: OperationRef,
        inputs: Mapping[str, Any],
        limits: CallLimits,
        invoke: Invoke,
        *,
        direct: bool = False,
    ) -> tuple[BrokerAnswer, dict[str, Any]]:
        """Reserve, leave the transaction for I/O, then fence and persist its answer."""
        from .remote import Unchecked

        intent = self._intent(step, operation, inputs)
        model = operation.effect == "generate"
        s = self.s
        for _ in range(MAX_ATTEMPTS):
            with s.lock, s.store.write():
                row = self._current()
                slot = row["slots"].setdefault(
                    operation.id,
                    {
                        "index": len(row["slots"]),
                        "intent": asdict(intent),
                        "generation": self.generation,
                        "evidence": self.evidence,
                        "direct": direct,
                        "attempts": [],
                    },
                )
                _require(
                    slot["intent"] == asdict(intent)
                    and slot["generation"] == self.generation
                    and slot["evidence"] == self.evidence
                    and slot["direct"] == direct
                )
                attempts = slot["attempts"]
                _require(len(attempts) <= MAX_ATTEMPTS)
                for index, attempt in enumerate(attempts, 1):
                    _require(
                        attempt["attempt"] == index
                        and attempt["reserved_tokens"] == limits.max_model_tokens
                    )
                    if index < len(attempts) or "receipt" not in slot:
                        _require(attempt["status"] in RETRIED or attempt["status"] == "unanswered")
                if "receipt" in slot:
                    status = slot["receipt"]["status"]
                    if slot.get("limit"):
                        _require(model and status == "limited")
                    else:
                        _require(bool(attempts))
                        last = attempts[-1]["status"]
                        _require(
                            last == status
                            or (
                                last == "unanswered"
                                and len(attempts) == MAX_ATTEMPTS
                                and status == "unavailable"
                            )
                        )
                binding = replace(intent.binding, attempt=max(1, len(attempts)))
                call = BrokerCall(operation, dict(inputs), binding, limits)
                if "receipt" in slot:
                    return self._replay(call, intent, slot, direct)
                now = s.clock()
                if len(attempts) == MAX_ATTEMPTS:
                    # Crashed after reserving the last attempt. Never send a fourth.
                    return self._complete(row, slot, intent, call, _failure("unavailable", now))
                day = datetime.fromisoformat(now).astimezone(UTC).date().isoformat()
                if model:
                    self._require_fresh()
                    reason = _reserve(s, call, day) if self.known_budget else "budget_unverified"
                    if reason:
                        slot["limit"] = reason
                        return self._complete(row, slot, intent, call, _failure("limited", now))
                    row["spend"] = self._spend()
                binding = replace(binding, attempt=len(attempts) + 1)
                call = replace(call, binding=binding)
                attempts.append(
                    {
                        "attempt": binding.attempt,
                        "at": now,
                        "day": day,
                        "reserved_tokens": limits.max_model_tokens,
                        "status": "unanswered",
                    }
                )
                self._save(row)

            # Recheck the committed reservation at dispatch, including for a native
            # extractor that does not pass through the service broker's lease checks.
            self.check_dispatch()
            began = time.monotonic()
            try:
                answer = invoke(call)
            except OSError:
                answer = _failure("unavailable", s.clock(), "broker_unavailable")
            if time.monotonic() - began > limits.seconds:
                answer = _failure("timeout", s.clock(), "client_timeout")
            try:
                self._check(call, answer, direct)
            except (Unchecked, TypeError, ValueError, KeyError, AttributeError, source.SourceError):
                answer = _failure("malformed", s.clock(), "output_malformed")
            with s.lock, s.store.write():
                row = self._current()
                slot = row["slots"][operation.id]
                _require(digest(dict(call.inputs)) == binding.inputs_digest)
                if model:
                    _reconcile(s, call, day, answer, direct=direct)
                    row["spend"] = self._spend()
                slot["attempts"][-1]["status"] = answer.status
                if answer.status not in RETRIED or binding.attempt >= MAX_ATTEMPTS:
                    return self._complete(row, slot, intent, call, answer)
                self._save(row)
            if model:
                time.sleep(s.broker_client.retry_pause)
        raise AssertionError("the last attempt always finishes its slot")

    def bind_evidence(
        self,
        request_id: str,
        edition: str | None,
        evidence: dict[str, Any],
        receipts: list[dict[str, Any]],
    ) -> None:
        expected = {
            key: slot["receipt"]
            for key, slot in self._row["slots"].items()
            if key.startswith(SOURCE_PREFIX)
        }
        _require(
            self.request_id == request_id
            and self._row["edition"] == edition
            and len(receipts) == len(expected) == len(source.SNAPSHOT_READS)
            and {r["operation"]: r for r in receipts} == expected
        )
        bindings = {
            key: {"step": r["step"], "digest": r["source"]["digest"]} for key, r in expected.items()
        }
        times = [datetime.fromisoformat(r["source"]["as_of"]) for r in expected.values()]
        _require(
            bindings == evidence["bindings"]
            and digest(bindings) == evidence["digest"]
            and min(times).isoformat() == evidence["as_of"]
            and max(times).isoformat() == evidence["latest"]
        )
        self._require_fresh()
        self.evidence = evidence["digest"]

    def verify_run(self, run: dict[str, Any]) -> None:
        """Compare the computed run with every committed slot before publishing it."""
        row = self._current()
        receipts = run["receipts"]
        slots = row["slots"]
        _require(
            receipts_verified(run)
            and digest(run["release"]) == self.release_digest
            and run["id"] == self.run_id
            and run["request_id"] == self.request_id
            and run["edition"] == row["edition"]
            and run["evidence_generation"] == self.generation
            and run.get("source_mark", row["mark"]) == row["mark"]
            and len(receipts) == len(slots)
            and {r["operation_ref"]["id"]: r for r in receipts}
            == {key: slot.get("receipt") for key, slot in slots.items()}
        )

        if run["packet"] is not None:
            self._require_fresh()
            packet = run["packet"]
            _require(
                digest({k: v for k, v in packet.items() if k != "digest"}) == packet["digest"]
                and packet["evidence"]["receipts"]
                == [r["output_digest"] for r in receipts if r["output_digest"]]
                and packet["evidence"]["source_digest"] == self.evidence
                and run["source_evidence"]["digest"] == self.evidence
            )

    def finish(self, *, keep: bool = False) -> None:
        """Called inside the transaction publishing a review, refusal or refreshed packet."""
        with self.s.lock, self.s.store.write():
            self._current()
            if not keep:
                close_generation(self.s, self.workspace, self.run_id, self._row)


def close_generation(
    s: Any,
    team: str,
    run_id: str,
    expected: dict[str, Any] | None = None,
) -> None:
    """Keep accounting and digests only, even after a refusal. No public run is required."""
    with s.lock, s.store.write() as tx:
        row = s.get(JOURNAL, run_id, team, required=False)
        if expected is not None:
            _require(row == expected)
        if row is None or row["closed"]:
            return
        for slot in row["slots"].values():
            if (slot.get("receipt") or {}).get("status") == "ok":
                tx.delete(OUTPUTS, slot["intent"]["binding"]["call_id"], team)
        s.put(JOURNAL, run_id, team, {**row, "closed": True})


def retention_documents(s: Any, team: str, run_id: str) -> set[tuple[str, str]]:
    """Find only this run's journal, sealed generations and interrupted outputs."""
    documents = set()
    row = s.get(JOURNAL, run_id, team, required=False)
    if row is not None:
        documents.add((JOURNAL, run_id))
        first = row.get("first_generation", 1)
        _require(1 <= first <= row["generation"])
        for generation in range(first, row["generation"]):
            key = f"{run_id}:{generation}"
            saved = s.get(HISTORY, key, team)
            _require(saved["identity"] == row["identity"] and saved["generation"] == generation)
            documents.add((HISTORY, key))
        if not row["closed"]:
            for slot in row["slots"].values():
                if (slot.get("receipt") or {}).get("status") == "ok":
                    binding = slot["intent"]["binding"]
                    _require(binding["run_id"] == run_id and binding["workspace"] == team)
                    documents.add((OUTPUTS, binding["call_id"]))
    if s.get("model_use", run_id, team, required=False) is not None:
        documents.add(("model_use", run_id))
    return documents


def discard_unpublished(s: Any, team: str, run_id: str) -> dict[str, int]:
    """Fold private work into content-free counts when no run will own its retention."""
    from ..recording import PRICING_V2_RUN

    with s.lock, s.store.write() as tx:
        _require(s.get(PRICING_V2_RUN, run_id, team, required=False) is None)
        counts = {"attempts": 0, "unanswered": 0, "model_calls": 0, "model_tokens": 0}
        for kind, key in retention_documents(s, team, run_id):
            if kind in {JOURNAL, HISTORY}:
                row = s.get(kind, key, team)
                for slot in row["slots"].values():
                    counts["attempts"] += len(slot["attempts"])
                    counts["unanswered"] += sum(
                        attempt["status"] == "unanswered" for attempt in slot["attempts"]
                    )
            elif kind == "model_use":
                spend = s.get(kind, key, team)
                counts.update(model_calls=spend["calls"], model_tokens=spend["tokens"])
            tx.delete(kind, key, team)
        return counts
