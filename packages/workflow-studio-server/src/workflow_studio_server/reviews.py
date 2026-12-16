"""Trusted local review transactions; LangGraph owns only pause/continuation.

There is one reviewer per immutable packet. No endpoint edits a packet, changes
roles, executes external effects, or accepts arbitrary graph resume state.
"""

from contextlib import nullcontext
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from workflow_studio_sdk.certified_types import draft_output
from workflow_studio_sdk.contracts import bound_value
from workflow_studio_sdk.origins import classify_origin
from workflow_studio_sdk.reviews import DecisionRequest, ReviewRecord
from workflow_studio_sdk.validation import AI_SUMMARY_FIELD, approved_result, review_annotation

from . import evidence, finance, freshness, recording, versions
from .contracts import Denied, Operation, Workflow, check_payload, digest, encoded
from .health import Timing
from .store.due import schedule
from .validation import check_projection

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime


def refuse_blocked(s: "WorkflowRuntime", team: str, subject: str) -> None:
    block = s.get("caller_block", subject, team, required=False)
    if block and block.get("blocked", True):
        raise Denied("caller_blocked", "This caller is blocked.", 403)


def authorize(s: "WorkflowRuntime", team: str, subject: str, permission: str) -> None:
    refuse_blocked(s, team, subject)
    record = s.get("principal", subject, team, required=False)
    if not record or not record.get("enabled") or permission not in record.get("permissions", []):
        raise Denied(
            "permission_denied", "This fixture identity does not have current permission.", 403
        )


def authorize_submitter(s: "WorkflowRuntime", team: str, subject: str | None) -> None:
    try:
        authorize(s, team, subject or "", "read")
        authorize(s, team, subject or "", "submit")
    except Denied as error:
        if error.code not in {"permission_denied", "caller_blocked"}:
            raise
        raise Denied("access_revoked", "The submitter no longer has current access.", 403) from None


def atomic(
    s: "WorkflowRuntime",
    team: str,
    records: list[tuple[str, str, dict[str, Any]]],
    *,
    within_transaction: bool = False,
) -> None:
    with nullcontext() if within_transaction else s.store.write():
        for kind, key, body in records:
            finance.write(s, team, kind, key, body)


def record(s: "WorkflowRuntime", team: str, review_id: str) -> dict[str, Any]:
    raw = s.get("review", review_id, team)
    try:
        parsed = ReviewRecord.model_validate(raw)
        if parsed.packet.id != review_id:
            raise ValueError("Review identity mismatch.")
    except (ValueError, TypeError):
        raise Denied("review_integrity", "The review packet failed verification.", 409) from None
    return raw


def binding(s: "WorkflowRuntime", team: str, run: dict[str, Any], review: dict[str, Any]) -> None:
    packet = review["packet"]
    if (
        packet["run_id"] != run["id"]
        or packet["release_id"] != run["release_id"]
        or packet["release_digest"] != run["release_digest"]
        or packet["submitter"] != run.get("_submitter")
        or packet["id"] != run.get("_review_id")
    ):
        raise Denied("review_integrity", "The packet does not match this run.", 409)
    for receipt_id, expected in packet["receipt_digests"].items():
        if digest(s.receipt(team, run["id"], receipt_id)) != expected:
            raise Denied("review_integrity", "Reviewed evidence changed.", 409)


def live(s: "WorkflowRuntime", team: str, run: dict[str, Any], review: dict[str, Any]) -> None:
    from . import scope_grants

    binding(s, team, run, review)
    packet = review["packet"]
    evidence.check(s, team, run, list(packet["receipt_digests"]))
    if finance.protected_id(packet["workflow_id"]) or run.get("_finance"):
        decision = review["decision"]
        finance.eligible(s, team, run, reviewer=decision["reviewer"] if decision else None)
    now = datetime.fromisoformat(s.clock())
    if now >= min(
        datetime.fromisoformat(packet["expires_at"]),
        datetime.fromisoformat(packet["created_at"])
        + timedelta(seconds=s.review_policy.expires_after_seconds),
    ):
        raise Denied(
            "review_expired", "The review expired. Start a new run with current evidence.", 409
        )
    authorize_submitter(s, team, packet["submitter"])
    rel = s.release(team, run["release_id"])
    scope_grants.require_record(s, team, packet["submitter"], rel, run["inputs"])
    if rel["digest"] != packet["release_digest"]:
        raise Denied("review_integrity", "The reviewed release changed.", 409)
    for op in rel["material"]["operations"].values():
        s._assert_approved(team, Operation.model_validate(op))
    if not run.get("_finance"):
        freshness.check(
            s, team, run, packet["evidence_max_age_seconds"], list(packet["receipt_digests"])
        )
    if review["decision"]:
        authorize(s, team, review["decision"]["reviewer"], "read")
        authorize(s, team, review["decision"]["reviewer"], "review")
        scope_grants.require_record(s, team, review["decision"]["reviewer"], rel, run["inputs"])


def draft_annotation(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], spec: Workflow, release: dict[str, Any]
) -> dict[str, Any]:
    """Read the optional AI draft a certified workflow shows, from its verified model receipt.

    The pinned graph and the release's type decide whether a draft may appear and which
    step writes it. The model's status only decides whether there is text to show; it never
    reaches a rule, a route or the saved result.
    """
    source = review_annotation(spec, types=s.release_types(release))
    if source is None:
        return {}
    try:
        node = next(node for node in spec.nodes if node.id == source)
        receipt = s.receipt(team, run["id"], run["receipts"][source])
        model = receipt["model"]
        if receipt["origin"] != "ai_draft" or receipt["operation_id"] != node.operation:
            raise ValueError("The draft must come from the pinned model step.")
        if model["status"] != "candidate":
            if receipt["payload"]:
                raise ValueError("A reply that is not a candidate carries no draft.")
            return {}
        operation = Operation.model_validate(release["material"]["operations"][node.operation])
        check_payload(operation.outputs, receipt["payload"])
        return {AI_SUMMARY_FIELD: receipt["payload"][draft_output(operation)]}
    except (KeyError, ValueError, TypeError, StopIteration):
        raise Denied("review_integrity", "The AI draft failed verification.", 409) from None


def approved_fields(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], review: dict[str, Any]
) -> dict[str, Any]:
    """Return the reviewed fields a save may carry: the packet less its verified AI draft."""
    release = s.release(team, run["release_id"])
    spec = Workflow.model_validate(release["material"]["spec"])
    packet = review["packet"]
    try:
        fields, _ = approved_result(
            spec, packet["fields"], packet["origins"], types=s.release_types(release)
        )
    except ValueError:
        raise Denied("review_integrity", "The reviewed fields failed verification.", 409) from None
    shown = {name: value for name, value in packet["fields"].items() if name not in fields}
    if shown != draft_annotation(s, team, run, spec, release):
        raise Denied("review_integrity", "The reviewed AI draft failed verification.", 409)
    return fields


def prepare(
    s: "WorkflowRuntime", team: str, run_id: str, node_id: str, epoch: int
) -> dict[str, Any]:
    confirmation = freshness.confirm_running(s, team, run_id, epoch)
    with s.lock:
        if confirmation is not None:
            confirmation.validate(s)
        run = s.assert_worker(team, run_id, epoch)
        authorize_submitter(s, team, run.get("_submitter"))
        if run.get("_review_id"):
            saved = record(s, team, run["_review_id"])
            binding(s, team, run, saved)
            if saved["packet"]["node_id"] != node_id:
                raise Denied("review_integrity", "The review step does not match.", 409)
            if node_id in run["receipts"]:
                s.receipt(team, run_id, run["receipts"][node_id])
                return {"outcome": saved["status"]}
            if run["next_node"] != node_id or run["_execution"]["phase"] != "ready":
                raise Denied("step_denied", "This review is not ready.", 409)
            live(s, team, run, saved)
            return {"review_id": saved["packet"]["id"]}
        if (
            run["status"] != "running"
            or run["next_node"] != node_id
            or run["_execution"]["phase"] != "ready"
        ):
            raise Denied("step_denied", "This review is not ready.", 409)
        rel = s.release(team, run["release_id"])
        spec = Workflow.model_validate(rel["material"]["spec"])
        node = next(n for n in spec.nodes if n.id == node_id)
        assert node.kind == "review" and node.review is not None
        fields, origins = {}, {}
        for name, source in node.bindings.items():
            if source.source == "input":
                payload, origin = run["inputs"], "caller"
            else:
                receipt = s.receipt(team, run_id, run["receipts"][source.source])
                payload, origin = receipt["payload"], evidence.consumed(receipt["origin"])
                if classify_origin(origins=[origin]) == "ai_draft":
                    origin = "ai_draft"
                if origin == "ai_draft" and any(
                    candidate.id == source.source and candidate.kind == "logic"
                    for candidate in spec.nodes
                ):
                    raise Denied(
                        "draft_authority", "AI output cannot authorize a review proposal.", 403
                    )
            exists, value = bound_value(payload, source)
            if exists:
                fields[name], origins[name] = value, origin
        check_projection(spec, rel["material"]["operations"], node, fields)
        # Only after the deterministic projection passes may the labelled draft be added.
        for name, value in draft_annotation(s, team, run, spec, rel).items():
            fields[name], origins[name] = value, "ai_draft"
        if len(encoded(fields).encode()) > 16000:
            raise Denied(
                "invalid_projection", "The mapped result exceeds its schema or payload bounds.", 422
            )
        timestamp = s.clock()
        review_id = "rev_" + uuid4().hex[:24]
        packet = {
            "schema_version": 1,
            "id": review_id,
            "run_id": run_id,
            "workflow_id": spec.id,
            "release_id": run["release_id"],
            "release_digest": run["release_digest"],
            "node_id": node_id,
            "submitter": run["_submitter"],
            "fields": fields,
            "origins": origins,
            "receipt_digests": {
                key: digest(s.receipt(team, run_id, key)) for key in run["receipts"].values()
            },
            "created_at": timestamp,
            "expires_at": (
                datetime.fromisoformat(timestamp)
                + timedelta(
                    seconds=min(
                        node.review.expires_after_seconds, s.review_policy.expires_after_seconds
                    )
                )
            ).isoformat(),
            "evidence_max_age_seconds": min(
                node.review.evidence_max_age_seconds, s.review_policy.evidence_max_age_seconds
            ),
        }
        saved = {
            "packet": packet,
            "packet_digest": digest(packet),
            "status": "pending",
            "decision": None,
        }
        run["_review_id"] = review_id
        ReviewRecord.model_validate(saved)
        is_finance = finance.protected_id(spec.id)
        with finance.transaction(s) if is_finance else nullcontext():
            live(s, team, run, saved)
            atomic(
                s,
                team,
                [("review", review_id, saved), ("run", run_id, run)],
                within_transaction=is_finance,
            )
        s._boundary("review_prepared", run_id, node_id)
        return {"review_id": review_id}


def _decision_inputs(
    s: "WorkflowRuntime", team: str, subject: str, review_id: str, request: DecisionRequest
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Authorize before disclosure to the broker and again before recording. Replays do no I/O."""
    authorize(s, team, subject, "read")
    authorize(s, team, subject, "review")
    saved = record(s, team, review_id)
    packet = saved["packet"]
    is_finance = finance.protected_id(packet["workflow_id"])
    if not is_finance:
        s.type_read_check(
            team, subject, s.release(team, packet["release_id"]), run_id=packet["run_id"]
        )
    if subject == packet["submitter"]:
        raise Denied(
            "independent_reviewer",
            "A different fixture identity must review this proposal.",
            403,
        )
    finance.review_identity(s, team, subject, packet)
    if request.packet_digest != saved["packet_digest"]:
        raise Denied("review_conflict", "This is not the packet that was reviewed.", 409)
    if saved["decision"]:
        prior = saved["decision"]
        if (
            all(prior[k] == v for k, v in request.model_dump().items())
            and prior["reviewer"] == subject
        ):
            if is_finance:
                binding(s, team, s.get("run", packet["run_id"], team), saved)
            return saved, None
        raise Denied(
            "review_conflict", "A decision already exists. Reload the recorded decision.", 409
        )
    recording.require_decisions(s, team)
    run = s.get("run", packet["run_id"], team)
    if run.get("_superseded_by"):
        raise Denied(
            "review_superseded",
            "The source changed when it was read again. Decide the new proposal.",
            409,
        )
    if run["status"] != "awaiting_review" or saved["status"] != "pending":
        raise Denied("review_not_waiting", "The run is not awaiting this review.", 409)
    # A suspended version would block the run after the decision; refuse it first.
    versions.require_runnable(s, team, run["release_id"])
    if is_finance:
        finance.authorize(s, team, subject, "review", finance.bound(run)["division"])
    release = s.release(team, run["release_id"])
    s._type_authorize(
        team,
        subject,
        Workflow.model_validate(release["material"]["spec"]),
        s.release_pack(release),
        "review",
    )
    return saved, run


def decide(
    s: "WorkflowRuntime", team: str, subject: str, review_id: str, request: DecisionRequest
) -> dict[str, Any]:
    timing = Timing()
    committed = False
    try:
        confirmation = None
        if s.broker_client.remote:
            with timing.locked(s.lock):
                saved, run = _decision_inputs(s, team, subject, review_id, request)
                if run is None:
                    return saved
                snapshot = None if run.get("_finance") else freshness.capture(s, team, run["id"])
            if snapshot is not None:
                confirmation = freshness.reread(s, snapshot)
        with timing.locked(s.lock):
            if confirmation is not None and not confirmation.snapshot.owns(s):
                raise Denied("worker_fenced", "This writer no longer owns the review.", 409)
            with s.joined():
                saved, run = _decision_inputs(s, team, subject, review_id, request)
                if run is None:
                    return saved
                if confirmation is not None:
                    confirmation.validate(s)
                packet = saved["packet"]
                live(s, team, run, saved)
                saved["decision"] = {
                    "id": "dec_" + uuid4().hex[:24],
                    "reviewer": subject,
                    "role": "reviewer",
                    "decided_at": s.clock(),
                    **request.model_dump(),
                }
                saved["status"] = "approved" if request.decision == "approve" else "rejected"
                run["status"] = "queued"
                run["_execution"]["epoch"] += 1
                s._event(run, "review_decided")
                recording.change(
                    s,
                    team,
                    subject,
                    "review_decision",
                    "review",
                    review_id,
                    digest(saved["decision"]),
                    recording.Change("review", review_id, saved),
                    packet_digest=saved["packet_digest"],
                    request_id=run["id"],
                )
                finance.write(s, team, "run", run["id"], run)
            committed = True
            s._boundary("review_decided", run["id"], packet["node_id"])
            return saved
    finally:
        s.telemetry._emit("generic_decision", committed=committed, **timing.fields())


def finish(
    s: "WorkflowRuntime", team: str, run_id: str, node_id: str, epoch: int, decision_id: Any
) -> str:
    confirmation = freshness.confirm_running(s, team, run_id, epoch)
    with s.lock:
        if confirmation is not None:
            confirmation.validate(s)
        run = s.assert_worker(team, run_id, epoch)
        authorize_submitter(s, team, run.get("_submitter"))
        saved = record(s, team, run["_review_id"])
        live(s, team, run, saved)
        decision = saved["decision"]
        if (
            not decision
            or decision_id != decision["id"]
            or run["next_node"] != node_id
            or run["_execution"]["phase"] != "ready"
        ):
            raise Denied("review_denied", "No current decision authorizes continuation.", 409)
        outcome = saved["status"]
        receipt_id = "rcp_" + uuid4().hex[:24]
        payload = {
            "review_id": saved["packet"]["id"],
            "packet_digest": saved["packet_digest"],
            "decision_id": decision_id,
            "outcome": outcome,
        }
        receipt = {
            "id": receipt_id,
            "run_id": run_id,
            "node_id": node_id,
            "invocation_id": "inv_" + uuid4().hex[:24],
            "operation_id": "review",
            "release_digest": run["release_digest"],
            "request_digest": saved["packet_digest"],
            "content_digest": digest(payload),
            "origin": "human_decision",
            "payload": payload,
            "lineage": {},
            "captured_at": s.clock(),
            "integrity": "verified",
        }
        run["receipts"][node_id] = receipt_id
        run["steps"].append(
            {
                "sequence": len(run["steps"]) + 1,
                "node_id": node_id,
                "label": "Human review",
                "status": "completed",
                "time": s.clock(),
                "receipt_id": receipt_id,
                "outcome": outcome,
            }
        )
        if outcome == "rejected":
            run.update(status="rejected", next_node=None, finished_at=s.clock())
            s._event(run, "review_rejected")
        else:
            spec = Workflow.model_validate(s.release(team, run["release_id"])["material"]["spec"])
            run["next_node"] = next(e.target for e in spec.edges if e.source == node_id)
        is_finance = finance.protected_id(saved["packet"]["workflow_id"])
        with finance.transaction(s) if is_finance else nullcontext():
            if is_finance:
                live(s, team, run, saved)
            atomic(
                s,
                team,
                [("receipt", receipt_id, receipt), ("run", run_id, run)],
                within_transaction=is_finance,
            )
        s._boundary("review_completed", run_id, node_id)
        return str(outcome)


def expire_waiting(s: "WorkflowRuntime", *, sweep: bool = True, dispatching: bool = False) -> bool:
    changed = False
    from . import review_deadlines
    from .due_work import BATCH_SIZE

    now = datetime.fromisoformat(s.clock())
    index = schedule(s.store)
    keys = index.expiry(now, s.review_policy.expires_after_seconds, BATCH_SIZE) if sweep else []
    if dispatching and len(keys) < BATCH_SIZE:
        keys.extend(index.review_checks(BATCH_SIZE - len(keys)))
    for run_id, team in dict.fromkeys(keys):
        run = s._verified_run(team, run_id)
        if run is None or run["status"] != "awaiting_review":
            continue
        try:
            saved = record(s, team, run["_review_id"])
            binding(s, team, run, saved)
            if saved["status"] != "pending":
                raise Denied("review_integrity", "The pending review is inconsistent.", 409)
        except Denied:
            # Preserve the damaged review for diagnosis; do not starve unrelated work.
            run.update(
                status="blocked",
                reason={
                    "code": "review_integrity",
                    "message": "The pending review failed verification.",
                },
                finished_at=s.clock(),
            )
            s._event(run, "blocked")
            s.put("run", run_id, team, run)
            changed = True
            continue
        if now >= review_deadlines.expiry(s, saved["packet"]):
            saved["status"] = "expired"
            run.update(
                status="blocked",
                reason={
                    "code": "review_expired",
                    "message": "The review expired. Start a new run with current evidence.",
                },
                finished_at=s.clock(),
            )
            s._event(run, "blocked")
            atomic(s, team, [("review", run["_review_id"], saved), ("run", run_id, run)])
            changed = True
    return changed
