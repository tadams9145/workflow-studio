"""Connect the durable desk intent and verified public SDK run."""

import json
import sqlite3
from collections.abc import Callable
from typing import Any

from workflow_studio_sdk import (
    BoundWorkflow,
    Client,
    DecisionRequest,
    ReleaseContract,
    ReviewRecord,
    RunHandle,
    StudioRequestError,
)
from workflow_studio_sdk.contracts import digest
from workflow_studio_sdk.models import RunView

from .session import Identity
from .storage import Store, encode, now
from .web import BUSINESS_SOURCE_ERRORS, DeskError, integrity, studio_error, unavailable

_REASON = {
    "stale_source": "The synthetic source is outside the fixture freshness limit.",
    "fixture_unavailable": "The synthetic agreement or confirmed ACR revision is unavailable.",
    "review_expired": "The review packet expired.",
    "review_evidence_stale": "The reviewed evidence is no longer current.",
    "review_denied": "The review did not authorize publication.",
    "operation_revoked": "A pinned operation was revoked.",
    "release_unavailable": "The pinned release is unavailable.",
    "review_integrity": "The review evidence did not pass verification.",
    "finance_case_superseded": "A newer source generation or assessment is current.",
    "finance_case_unregistered": "Register the source snapshot before submitting an assessment.",
}
_FIELDS = {
    "acr_id",
    "revision",
    "agreement_id",
    "recommendation",
    "guideline_version",
    "findings",
    "source_as_of",
    "synthetic",
}
type Binder = Callable[[Client], BoundWorkflow[Any, Any]]
type FinanceHandle = RunHandle[Any]


def require(principal: Identity, permission: str) -> None:
    if permission not in principal.permissions:
        raise DeskError(403, "permission_denied", "The current fixture identity lacks permission.")


def _intent_state(error: StudioRequestError, previous: str) -> str:
    if error.outcome in ("unknown", "read_only") or previous == "unknown":
        return "unknown"
    return "not_sent" if error.outcome == "not_sent" else "denied"


def _run_json(run: RunView, *, business: bool = False) -> dict[str, Any]:
    payload = run.model_dump(mode="json")
    if run.reason:
        code = run.reason.code
        reason = (BUSINESS_SOURCE_ERRORS.get(code) if business else None) or _REASON.get(code)
        payload["reason"] = {
            "code": code if reason else "studio_blocked",
            "message": reason or "Studio blocked this run. Inspect the retained evidence.",
        }
    return payload


class Desk:
    business_mode = False

    def __init__(self, store: Store, bind_workflow: Binder, workflow_id: str):
        self.store = store
        self.bind_workflow = bind_workflow
        self.workflow_id = workflow_id

    def bind_retained(self, client: Client, row: sqlite3.Row) -> BoundWorkflow[Any, Any]:
        try:
            return BoundWorkflow(client, self.store.contract(row))
        except ValueError:
            raise integrity() from None

    def summaries(self, client: Client, principal: Identity) -> list[dict[str, Any]]:
        rows = self.store.list(
            principal.team,
            unacknowledged_subject=principal.subject if self.business_mode else None,
        )
        # Request content goes to its submitter, reviewers and auditors only (06-SPECS.md
        # section 14); the desk lists nobody else's cached inputs.
        summaries = [self.store.view(row) for row in rows if _may_read(principal, row)]
        runs = {item["run_id"]: item for item in summaries if item["run_id"]}
        if runs and "review" in principal.permissions:
            for review in client.reviews():
                packet = review.packet
                item = runs.get(packet.run_id)
                if item is None:
                    continue
                if (
                    (packet.release_id, packet.release_digest)
                    != (item["release_id"], item["release_digest"])
                    or packet.workflow_id != self.workflow_id
                    or packet.submitter != item["subject"]
                    or item["review_summary"] is not None
                ):
                    raise integrity()
                item["review_summary"] = {
                    "review_id": packet.id,
                    "packet_digest": review.packet_digest,
                    "status": review.status,
                }
        return summaries

    def get(self, principal: Identity, assessment_id: str) -> sqlite3.Row:
        row = self.store.get(principal.team, assessment_id)
        # An unsubmitted intent holds request content that only its writer has seen. A
        # submitted one is read from the Studio, which applies the same rule.
        if row is None or (row["run_id"] is None and row["subject"] != principal.subject):
            raise unavailable()
        return row

    def prepare(
        self,
        client: Client,
        principal: Identity,
        key: str,
        inputs: dict[str, Any],
        supersedes: str | None,
    ) -> dict[str, Any]:
        if supersedes is not None:
            old = self.get(principal, supersedes)
            if json.loads(old["inputs"])["acr_id"] != inputs["acr_id"]:
                raise DeskError(409, "invalid_supersession", "Reassess the same ACR.")

        def validate(contract: ReleaseContract, values: dict[str, Any]) -> dict[str, Any]:
            retained: BoundWorkflow[dict[str, Any], Any] = BoundWorkflow(client, contract)
            snapshot = retained.validate_inputs(values)
            self.bind_workflow(client).validate_inputs(values)
            return snapshot

        row, created = self.store.prepare(
            principal.team, principal.subject, key, inputs, supersedes, validate_inputs=validate
        )
        if (
            row["subject"] != principal.subject
            or row["inputs"] != encode(inputs)
            or row["supersedes"] != supersedes
        ):
            raise DeskError(409, "idempotency_conflict", "This key belongs to a different intent.")
        if created:
            self.submit(self.bind_retained(client, row), row)
        return self.view(client, principal, self.get(principal, row["id"]))

    def submit(self, bound: BoundWorkflow[Any, Any], row: sqlite3.Row) -> None:
        try:
            run_id = bound.submit(json.loads(row["inputs"]), request_key=row["request_key"]).id
        except StudioRequestError as error:
            self.store.run_outcome(
                row, _intent_state(error, row["intent_state"]), studio_error(error).payload
            )
            raise
        try:
            self.store.run_outcome(row, "accepted", None, run_id)
        except sqlite3.IntegrityError:
            conflict = DeskError(
                409,
                "assessment_integrity",
                "The admitted run conflicts with a saved assessment.",
                "unknown",
            )
            self.store.run_outcome(row, "unknown", conflict.payload)
            raise conflict from None

    def inspect(
        self, client: Client, row: sqlite3.Row
    ) -> tuple[FinanceHandle, RunView, ReviewRecord | None]:
        if row["run_id"] is None:
            raise DeskError(409, "run_unavailable", "This assessment has no acknowledged run.")
        started = now()
        handle = self.bind_retained(client, row).reopen(row["run_id"])
        run = handle.inspect()
        if (
            (run.release_id, run.release_digest) != (row["release_id"], row["release_digest"])
            or encode(run.inputs) != row["inputs"]
            or run.id != row["run_id"]
        ):
            raise integrity()
        review = None
        if run.approval is not None:
            review = client.get_review(run.approval.review_id)
            packet = review.packet
            if (
                packet.run_id != run.id
                or packet.workflow_id != self.workflow_id
                or (packet.release_id, packet.release_digest)
                != (row["release_id"], row["release_digest"])
                or packet.submitter != row["subject"]
                or review.packet_digest != run.approval.packet_digest
            ):
                raise integrity()
            self.store.acknowledge_decision(row["id"], review)
        self.store.record_observation(row, run.status, review.status if review else None, started)
        return handle, run, review

    def readable(self, principal: Identity, row: sqlite3.Row) -> sqlite3.Row:
        """Refuse a drilldown to a reader the Studio would refuse, before asking it."""
        if not _may_read(principal, row):
            raise DeskError(
                403,
                "content_not_permitted",
                "Only the person who submitted this request, a reviewer, or an auditor can see "
                "its content.",
            )
        return row

    def view(self, client: Client, principal: Identity, row: sqlite3.Row) -> dict[str, Any]:
        self.readable(principal, row)
        if row["run_id"] is None:
            return self.store.view(row, subject=principal.subject)
        _, run, review = self.inspect(client, row)
        result = self.store.view(row, subject=principal.subject)
        result["run"] = _run_json(run, business=self.business_mode)
        result["review"] = review.model_dump(mode="json") if review else None
        return result

    def replay(self, client: Client, principal: Identity, row: sqlite3.Row) -> dict[str, Any]:
        if row["subject"] != principal.subject:
            raise DeskError(403, "permission_denied", "Only the original submitter can replay.")
        if row["run_id"] is None:
            self.submit(self.bind_retained(client, row), row)
        return self.view(client, principal, self.get(principal, row["id"]))

    def decide(
        self,
        client: Client,
        principal: Identity,
        row: sqlite3.Row,
        request: DecisionRequest,
    ) -> dict[str, Any]:
        _, _, review = self.inspect(client, row)
        if review is None:
            raise DeskError(409, "review_not_waiting", "This run has no review packet.")
        review_id = review.packet.id
        saved = self.store.prepare_decision(row, review_id, principal.subject, request)
        if (
            saved["subject"] != principal.subject
            or saved["review_id"] != review_id
            or saved["packet_digest"] != request.packet_digest
            or saved["decision"] != request.decision
            or saved["reason"] != request.reason
        ):
            raise DeskError(
                409, "idempotency_conflict", "This key belongs to a different decision."
            )
        if saved["intent_state"] == "accepted" and not self.business_mode:
            return self.view(client, principal, row)
        try:
            acknowledged = client.decide_review(review_id, request)
            if (
                acknowledged.decision is None
                or acknowledged.decision.reviewer != principal.subject
                or digest(acknowledged.packet) != digest(review.packet)
            ):
                raise StudioRequestError("Decision did not match.", outcome="unknown")
        except StudioRequestError as error:
            self.store.decision_outcome(
                row["id"],
                request.idempotency_key,
                _intent_state(error, saved["intent_state"]),
                studio_error(error).payload,
            )
            raise
        self.store.acknowledge_decision(row["id"], acknowledged)
        return self.view(client, principal, row)

    def consume(
        self, client: Client, principal: Identity, row: sqlite3.Row, authorize: Callable[[], None]
    ) -> dict[str, Any]:
        handle, run, review = self.inspect(client, row)
        if (
            run.status != "completed"
            or run.result is None
            or run.result.review != "approved"
            or review is None
            or review.status != "approved"
            or review.decision is None
        ):
            raise DeskError(409, "not_approved", "A completed approved result is required.")
        result = run.result
        fields = result.fields
        if (
            set(fields) != _FIELDS
            or fields["synthetic"] is not True
            or fields["recommendation"] not in ("continue", "return")
            or any(fields[key] != value for key, value in run.inputs.items())
            or digest(fields) != digest(review.packet.fields)
            or result.origins != review.packet.origins
        ):
            raise integrity()
        trace = handle.trace(result.receipt_id, max_depth=0, max_receipts=1)
        if (
            not trace.receipts
            or trace.receipts[0].id != result.receipt_id
            or trace.receipts[0].content_digest != digest(fields)
        ):
            raise integrity()
        authorize()
        self.store.save_handoff(
            row,
            {
                "fields": fields,
                "run_id": run.id,
                "release_id": run.release_id,
                "release_digest": run.release_digest,
                "packet_digest": review.packet_digest,
                "decision": review.decision.decision,
                "decision_id": review.decision.id,
                "review_decision": review.decision.model_dump(mode="json"),
                "publication_receipt_id": result.receipt_id,
                "saved_at": now(),
                "springboard_status": "not_connected",
                "record_type": "local_coe",
                "synthetic": True,
            },
        )
        return self.view(client, principal, row)

    def evidence(self, client: Client, row: sqlite3.Row) -> dict[str, Any]:
        handle, run, review = self.inspect(client, row)
        trace = handle.trace(max_depth=8, max_receipts=16)
        payload = _run_json(run, business=self.business_mode)
        return {
            "run_id": run.id,
            "trace": {
                "receipts": [receipt.model_dump(mode="json") for receipt in trace.receipts],
                "truncated": trace.truncated,
                "cycles": trace.cycles,
            },
            "diagnostics": {
                "status": run.status,
                "reason": payload["reason"],
                "execution": payload["execution"],
                "review_status": review.status if review else None,
            },
        }

    def events(
        self,
        client: Client,
        principal: Identity,
        row: sqlite3.Row,
        *,
        limit: int,
        reconcile: bool,
    ) -> dict[str, Any]:
        self.readable(principal, row)
        if row["reconciliation_required"] and not reconcile:
            raise DeskError(
                410, "cursor_expired", "Reconcile against the current run before pulling."
            )
        if reconcile and not row["reconciliation_required"]:
            raise DeskError(409, "cursor_current", "The event cursor does not need reconciliation.")
        handle, run, _ = self.inspect(client, row)
        cursor = None if reconcile else row["cursor"]
        try:
            page = handle.get_events(cursor=cursor, limit=limit)
        except StudioRequestError as error:
            if error.code == "cursor_expired":
                self.store.expire_events(row)
            raise
        if page.run_id != run.id or (page.release_id, page.release_digest) != (
            row["release_id"],
            row["release_digest"],
        ):
            raise integrity()
        snapshot = None
        if reconcile:
            snapshot = {
                "run_id": run.id,
                "release_id": run.release_id,
                "release_digest": run.release_digest,
                "status": run.status,
                "reconciled_at": now(),
            }
        try:
            if not self.store.save_events(row, page, snapshot):
                raise DeskError(409, "cursor_changed", "Refresh the saved cursor and pull again.")
        except (sqlite3.IntegrityError, ValueError):
            raise integrity() from None
        return self.view(client, principal, row)


def _may_read(principal: Identity, row: sqlite3.Row) -> bool:
    """The Studio's content rule, for what the desk keeps itself."""
    return row["subject"] == principal.subject or bool(
        {"review", "read_evidence"} & set(principal.permissions)
    )
