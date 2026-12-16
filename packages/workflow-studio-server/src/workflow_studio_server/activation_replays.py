"""Immutable, bounded activation history, separate from the frozen submission.

The mutable lifecycle total remains the backwards-compatible latest summary. Only
an actual replay in the activation transaction creates an individual receipt.
"""

from typing import TYPE_CHECKING, Any

from pydantic import Field

from . import pricing_cases, recording, reviews, type_cases, versions
from .audit_chain import AuditFailure
from .contracts import Denied, Wire, digest
from .pricing_case_runner import CaseResult
from .type_case_runner import Result, TypeCaseResult
from .type_summary import Hex

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

INDEX = "activation_replay_index"
RECEIPT = "activation_replay"
PAGE_SIZE = 10
Submission = type_cases.TypeReleaseEvidence | pricing_cases.ReleaseEvidence


class Receipt(versions.ActivationCases):
    sequence: int = Field(ge=1)
    cases_digest: Hex
    submission_digest: Hex
    results_digest: Hex
    results: list[TypeCaseResult | CaseResult] = Field(min_length=3, max_length=12)


class Index(Wire):
    release_id: str
    release_digest: Hex
    count: int = Field(ge=0)
    legacy_totals: versions.ActivationCases | None


class History(Wire):
    release_id: str
    release_digest: Hex
    legacy_totals: versions.ActivationCases | None
    receipts: list[Receipt]
    next_before: int | None


def _invalid() -> Denied:
    return Denied("integrity_failed", "Activation evidence could not be verified.", 409)


def _binding(
    s: "WorkflowRuntime",
    team: str,
    index: Index,
    number: int,
) -> tuple[Receipt, int]:
    """Verify both sides of the recorder's link without scanning the audit journal."""
    key = f"{index.release_id}@{number}"
    signed = s.store.signed(RECEIPT, key, team)
    if signed is None:
        raise _invalid()
    body, _, sequence = signed
    event_key = recording.entry_id(sequence)
    event = s.get("security_audit", event_key, team, required=False)
    if not event or s.get("audit_access", event_key, team, required=False) is not None:
        raise _invalid()
    try:
        row = Receipt.model_validate(body)
        s.audit_chain._check_entry(team, event, sequence, event["previous_hash"])
        # An older replay attested the index as it stood at that activation.
        expected = {**index.model_dump(), "count": number}
        if (
            recording.journal_identity("security_audit", event_key, event) != sequence
            or event["action"] != "activate"
            or event["kind"] != "release_governance"
            or event["actor"] != row.ran_by
            or event["target"] != index.release_id
            or event["digest"] != index.release_digest
            or {"kind": RECEIPT, "id": key, "digest": digest(body)} not in event["changes"]
            or {"kind": INDEX, "id": index.release_id, "digest": digest(expected)}
            not in event["changes"]
        ):
            raise _invalid()
    except (ValueError, TypeError, KeyError, AuditFailure):
        raise _invalid() from None
    return row, sequence


def _index(s: "WorkflowRuntime", team: str, evidence: Submission) -> Index:
    key = evidence.release_id
    signed = s.store.signed(INDEX, key, team)
    aggregate = s.store.signed("activation_cases", key, team)
    try:
        if signed is None:
            if (aggregate and aggregate[2]) or s.get(RECEIPT, f"{key}@1", team, required=False):
                raise _invalid()
            # An older writer kept only totals and no bound audit sequence.
            index = Index(
                release_id=key,
                release_digest=evidence.release_digest,
                count=0,
                legacy_totals=versions.ActivationCases.model_validate(aggregate[0])
                if aggregate
                else None,
            )
        else:
            index = Index.model_validate(signed[0])
    except ValueError:
        raise _invalid() from None
    for item in (index, index.legacy_totals):
        if item and (item.release_id != key or item.release_digest != evidence.release_digest):
            raise _invalid()
    if signed is not None:
        latest, sequence = _binding(s, team, index, index.count)
        if (
            index.count < 1
            or signed[2] != sequence
            or not aggregate
            or aggregate[2] != sequence
            or aggregate[0] != latest.model_dump(include=set(versions.ActivationCases.model_fields))
            or s.get(RECEIPT, f"{key}@{index.count + 1}", team, required=False) is not None
        ):
            raise _invalid()
    return index


def append(
    s: "WorkflowRuntime",
    team: str,
    evidence: Submission,
    results: list[Result],
    totals: dict[str, Any],
) -> tuple[recording.Change, ...]:
    """Prepare both authority writes for the activation event in governance.transition."""
    index = _index(s, team, evidence)
    index.count += 1
    rows = [row.model_dump() for row in results]
    receipt = Receipt.model_validate(
        {
            **totals,
            "sequence": index.count,
            "cases_digest": evidence.run.cases_digest,
            "submission_digest": evidence.run.results_digest,
            "results_digest": digest(rows),
            "results": rows,
        }
    )
    return (
        recording.Change(
            RECEIPT, f"{index.release_id}@{index.count}", receipt.model_dump(), insert=True
        ),
        recording.Change(INDEX, index.release_id, index.model_dump()),
    )


def history(
    s: "WorkflowRuntime", team: str, actor: str, release_id: str, before: int | None = None
) -> History:
    with s.lock:
        reviews.authorize(s, team, actor, "read")
        evidence = type_cases.release_evidence(s, team, actor, release_id)
        type_cases.verify_submission(s.release(team, release_id), evidence)
        index = _index(s, team, evidence)
        newest = index.count if before is None else min(before - 1, index.count)
        end = max(newest - PAGE_SIZE, 0)
        rows = []
        for number in range(newest, end, -1):
            row, _ = _binding(s, team, index, number)
            if (
                row.release_id != release_id
                or row.release_digest != evidence.release_digest
                or row.sequence != number
                or row.cases_digest != evidence.run.cases_digest
                or row.submission_digest != evidence.run.results_digest
                or row.results_digest != digest([item.model_dump() for item in row.results])
                or not row.rerun
                or not (row.total == row.passed == len(row.results))
                or not type_cases._complete(evidence, list(row.results))
            ):
                raise _invalid()
            rows.append(row)
        return History(
            release_id=release_id,
            release_digest=evidence.release_digest,
            legacy_totals=index.legacy_totals,
            receipts=rows,
            next_before=end + 1 if end else None,
        )
