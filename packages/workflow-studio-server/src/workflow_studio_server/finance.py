"""Trusted case generations and exact disposition claims for the offline ACR fixture."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from . import recording, reviews
from .contracts import Denied, Operation, Workflow, check_payload, digest
from .finance_models import (
    MAX_SEQUENCE,
    Assignment,
    CaseAssignment,
    CaseList,
    CaseSnapshot,
    CaseSummary,
    CaseUpdate,
    Claim,
    Disposition,
    PolicyView,
    RequestIntent,
    SourceDossier,
)

if TYPE_CHECKING:
    from .finance_domain import FinanceDomainError
    from .runtime import WorkflowRuntime

DISCLAIMER = (
    "Fictional offline demonstration. This policy, routing and any downstream status are synthetic."
)
ROLES = {
    "author": "specialist",
    "reviewer": "independent_coe",
    "observer": "controls_observer",
    "supervisor": "supervisor",
}
DIVISION = "DEMO"
APPROVAL_LEVEL = "DEMO-ZCAF-1"
WORKFLOW_ID = "finance-acr-business-v1"
# The demo's copy of the pricing review. Every check keyed on the ID applies to both.
DEMO_WORKFLOW_ID = "finance-acr-demo-v1"
WORKFLOW_IDS = frozenset({WORKFLOW_ID, DEMO_WORKFLOW_ID})
MODEL_OPERATION = "model.summary.v1"
OPERATION_IDS = frozenset(
    {"finance.acr.business.assess.v1", "finance.acr.business.opa-in-flight.v1"}
)
HISTORY_LIMIT = 50
CASE_LIMIT = 100


@contextmanager
def transaction(s: "WorkflowRuntime") -> Iterator[None]:
    # Checked facts and their writes commit together, in the store's write transaction.
    with s.store.write():
        yield


def write(s: "WorkflowRuntime", team: str, kind: str, key: str, body: dict[str, Any]) -> None:
    with s.store.write() as tx:
        tx.put(kind, key, team, body)


def provision(
    s: "WorkflowRuntime", team: str, *, reviewers: Mapping[str, bool] | None = None
) -> None:
    if reviewers is None:
        reviewers = {subject: subject == "reviewer" for subject in ROLES}
    for subject, can_review in reviewers.items():
        if s.get("finance_grant", subject, team, required=False) is None:
            grant = {
                "divisions": [DIVISION],
                "approval_levels": [APPROVAL_LEVEL] if can_review else [],
            }
            recording.change(
                s,
                team,
                "studio",
                "grant_scope",
                "finance_grant",
                subject,
                digest(grant),
                recording.Change("finance_grant", subject, grant),
                actor_kind="system",
            )


def authorize(
    s: "WorkflowRuntime", team: str, subject: str, permission: str, division: str = DIVISION
) -> None:
    grant = s.get("finance_grant", subject, team, required=False)
    principal = s.get("principal", subject, team, required=False)
    if (
        not principal
        or not principal.get("enabled")
        or not {"read", permission}.issubset(principal["permissions"])
        or division != DIVISION
        or not grant
        or division not in grant["divisions"]
        or (permission == "review" and APPROVAL_LEVEL not in grant["approval_levels"])
    ):
        raise Denied("finance_role_denied", "This fixture role cannot act in this division.", 403)


def policy(s: "WorkflowRuntime", team: str, subject: str) -> PolicyView:
    from . import finance_domain as domain

    with s.lock:
        authorize(s, team, subject, "read")
        roles = []
        # The desk contract displays at most eight grants. Include the caller first.
        grants = sorted(s.store.keys("finance_grant", team, -1))
        keys = ([subject] if subject in grants else []) + [k for k in grants if k != subject]
        for key in keys[:8]:
            grant = s.get("finance_grant", key, team)
            principal = s.get("principal", key, team, required=False)
            if not principal or not principal["enabled"] or "read" not in principal["permissions"]:
                continue
            rights = principal["permissions"]
            if "finance_assign" in rights:
                role = "supervisor"
            elif "review" in rights and APPROVAL_LEVEL in grant["approval_levels"]:
                role = "independent_coe"
            elif "submit" in rights:
                role = "specialist"
            else:
                role = "controls_observer"
            roles.append({"subject": key, "role": role, **grant})
        return PolicyView.model_validate(
            {
                "policy": domain.demo_policy(),
                "digest": domain.POLICY_DIGEST,
                "disclaimer": DISCLAIMER,
                "unresolved_decisions": ["C03", "C04", "C05", "C06", "C08", "C10", "C11", "C12"],
                "roles": roles,
            }
        )


def protected_id(workflow_id: object) -> bool:
    return workflow_id in WORKFLOW_IDS


def protected(workflow: Workflow) -> bool:
    return protected_id(workflow.id) or any(
        node.operation in OPERATION_IDS for node in workflow.nodes
    )


def verify_operation(operation: Operation) -> None:
    if operation.id not in OPERATION_IDS:
        return
    from . import finance_domain as domain

    if digest(operation) != domain.operation_digests()[operation.id]:
        raise release_error()


def release_error() -> Denied:
    return Denied(
        "finance_release_untrusted",
        "Use the pinned business workflow, operation definitions and demonstration evaluator.",
        409,
    )


def _demo_operation_digests(spec: Workflow) -> dict[str, str]:
    """The two Finance operations, and the exact built-in model operation when it is used."""
    from . import finance_domain as domain
    from .fixtures import operations

    expected = domain.operation_digests()
    if any(node.operation == MODEL_OPERATION for node in spec.nodes):
        expected[MODEL_OPERATION] = digest(next(o for o in operations() if o.id == MODEL_OPERATION))
    return expected


def release_pin(spec: Workflow, operations: dict[str, Any]) -> dict[str, Any] | None:
    if not protected(spec):
        return None
    from . import finance_domain as domain
    from . import pricing_validation

    execution = domain.workflow_execution_digest(spec)
    op_digests = {key: digest(value) for key, value in operations.items()}
    if spec.id == DEMO_WORKFLOW_ID:
        # Canvas block IDs are random, so the demo is pinned by structure.
        trusted = pricing_validation.pinned(spec) and op_digests == _demo_operation_digests(spec)
    else:
        trusted = (
            spec.id == domain.WORKFLOW_ID
            and execution == domain.workflow_execution_digest(domain.business_workflow())
            and op_digests == domain.operation_digests()
        )
    if not trusted:
        raise release_error()
    return {
        "workflow_execution_digest": execution,
        "operation_digests": op_digests,
        "evaluator_id": domain.EVALUATOR_ID,
        "evaluator_digest": domain.EVALUATOR_DIGEST,
        "policy_digest": domain.POLICY_DIGEST,
    }


def verify_release(s: "WorkflowRuntime", team: str, release: dict[str, Any]) -> dict[str, Any]:
    spec = Workflow.model_validate(release["material"]["spec"])
    pin = release_pin(spec, release["material"]["operations"])
    saved = s.get("finance_release", release["id"], team, required=False)
    if pin is None or saved != {"release_digest": release["digest"], "pin": pin}:
        raise release_error()
    return pin


def _domain_error(error: "FinanceDomainError") -> Denied:
    return Denied(error.code, "The synthetic source or assessment failed a business check.", 409)


def invoke(operation: Operation, values: dict[str, Any]) -> dict[str, Any]:
    from . import finance_domain as domain

    verify_operation(operation)
    try:
        if operation.id == domain.ASSESS_OPERATION:
            return domain.evaluate(values["dossier"])
        if operation.id == domain.OPA_OPERATION:
            return domain.check_in_flight_opa(values["dossier"])
    except domain.FinanceDomainError as error:
        raise _domain_error(error) from None
    raise release_error()


def _fresh(dossier: dict[str, Any], now: str) -> None:
    from . import finance_domain as domain

    try:
        domain.validate_freshness(dossier, now)
    except domain.FinanceDomainError as error:
        raise _domain_error(error) from None


def _is_fresh(dossier: dict[str, Any], now: str) -> bool:
    try:
        _fresh(dossier, now)
    except Denied:
        return False
    return True


def case(s: "WorkflowRuntime", team: str, acr_id: str) -> dict[str, Any]:
    saved = s.get("finance_case", acr_id, team, required=False)
    if saved is None:
        raise Denied("finance_case_unregistered", "The case is unavailable in this workspace.", 404)
    if saved["dossier"]["acr_id"] != acr_id:
        raise run_error()
    return saved


def run_error() -> Denied:
    return Denied(
        "finance_run_integrity", "The case and assessment binding failed verification.", 409
    )


def superseded() -> Denied:
    return Denied(
        "finance_case_superseded", "Use the current source generation and eligible assessment.", 409
    )


def bind_admission(
    s: "WorkflowRuntime", team: str, actor: str, release: dict[str, Any], run: dict[str, Any]
) -> None:
    pin = verify_release(s, team, release)
    dossier = run["inputs"]["dossier"]
    generation = run["inputs"]["generation"]
    authorize(s, team, actor, "submit", dossier["division"])
    saved = case(s, team, dossier["acr_id"])
    if generation != saved["generation"] or digest(dossier) != saved["dossier_digest"]:
        raise superseded()
    if saved["current_run_id"] is not None:
        _archive(s, team, saved, s.clock(), "A replacement assessment was admitted.")
    _fresh(dossier, s.clock())
    run["_finance"] = {
        "acr_id": dossier["acr_id"],
        "division": dossier["division"],
        "generation": generation,
        "revision": dossier["revision"],
        "source_as_of": dossier["source_as_of"],
        "coverage_complete": dossier["coverage_complete"],
        "dossier_digest": saved["dossier_digest"],
        "collected_at": saved["updated_at"],
        "admitted_at": s.clock(),
        "pin": pin,
    }
    saved["current_run_id"] = run["id"]
    write(s, team, "finance_case", dossier["acr_id"], saved)


def bound(run: dict[str, Any]) -> dict[str, Any]:
    binding = run.get("_finance")
    dossier = run["inputs"].get("dossier")
    if (
        not isinstance(binding, dict)
        or not isinstance(dossier, dict)
        or binding.get("generation") != run["inputs"].get("generation")
        or binding.get("dossier_digest") != digest(dossier)
        or any(
            binding.get(field) != dossier.get(field)
            for field in ("acr_id", "division", "revision", "source_as_of")
        )
    ):
        raise run_error()
    return binding


def eligible(
    s: "WorkflowRuntime",
    team: str,
    run: dict[str, Any],
    *,
    reviewer: str | None = None,
    disposition: bool = False,
) -> dict[str, Any]:
    binding = bound(run)
    saved = case(s, team, binding["acr_id"])
    role = saved["current_disposition"] if disposition else saved["current_run_id"]
    authority = role.get("run_id") if disposition and role is not None else role
    if (
        saved["generation"] != binding["generation"]
        or saved["dossier_digest"] != binding["dossier_digest"]
        or authority != run["id"]
    ):
        raise superseded()
    authorize(s, team, run["_submitter"], "submit", binding["division"])
    if reviewer is not None:
        authorize(s, team, reviewer, "review", binding["division"])
        if reviewer == run["_submitter"]:
            raise Denied(
                "independent_reviewer", "An independent fixture reviewer is required.", 403
            )
    release = s.release(team, run["release_id"])
    if (
        release["digest"] != run["release_digest"]
        or verify_release(s, team, release) != binding["pin"]
    ):
        raise release_error()
    _fresh(saved["dossier"], s.clock())
    return saved


def review_identity(s: "WorkflowRuntime", team: str, subject: str, packet: dict[str, Any]) -> None:
    if protected_id(packet["workflow_id"]):
        run = s.get("run", packet["run_id"], team)
        authorize(s, team, subject, "review", bound(run)["division"])


def record_disposition(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], review: dict[str, Any]
) -> dict[str, Any]:
    saved = eligible(s, team, run, reviewer=review["decision"]["reviewer"])
    fields = run["result"]["fields"]
    metadata = Disposition.model_validate(
        {
            "run_id": run["id"],
            "generation": saved["generation"],
            "review_id": review["packet"]["id"],
            "decision_id": review["decision"]["id"],
            "packet_digest": review["packet_digest"],
            "result_digest": digest(fields),
            "recommendation": fields["recommendation"],
            "published_at": run["finished_at"],
            "current": True,
        }
    ).model_dump()
    saved["current_disposition"] = metadata
    write(s, team, "finance_case", saved["dossier"]["acr_id"], saved)
    return metadata


def _case_run(s: "WorkflowRuntime", team: str, run_id: str | None) -> dict[str, Any] | None:
    if run_id is None:
        return None
    run = s.get("run", run_id, team)
    return {
        "run_id": run_id,
        "release_id": run["release_id"],
        "generation": bound(run)["generation"],
        "status": run["status"],
        "created_at": run["created_at"],
        "finished_at": run["finished_at"],
        "review_id": run.get("_review_id"),
    }


def _archive(
    s: "WorkflowRuntime", team: str, saved: dict[str, Any], when: str, reason: str
) -> None:
    dossier = saved["dossier"]
    acr_id = dossier["acr_id"]
    write(
        s,
        team,
        "finance_history",
        f"{acr_id}:{uuid4().hex}",
        {
            "generation": saved["generation"],
            "revision": dossier["revision"],
            "source_as_of": dossier["source_as_of"],
            "changed_at": when,
            "reason": reason,
            "run_id": saved["current_run_id"],
            "disposition": saved["current_disposition"],
        },
    )


def _current_disposition(
    s: "WorkflowRuntime", team: str, saved: dict[str, Any]
) -> dict[str, Any] | None:
    metadata = saved["current_disposition"]
    if metadata is None:
        return None
    current = disposition_current(s, team, metadata)
    return {**metadata, "current": current}


def downstream_view(saved: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    latest = saved["downstream"]
    return {
        **report,
        "current": bool(
            latest
            and report["generation"] == saved["generation"]
            and report["sequence"] == latest["sequence"]
        ),
    }


def _summary(s: "WorkflowRuntime", team: str, saved: dict[str, Any]) -> dict[str, Any]:
    dossier = saved["dossier"]
    now = s.clock()
    age = datetime.fromisoformat(now) - datetime.fromisoformat(saved["updated_at"])
    return {
        **{
            k: dossier[k]
            for k in ("acr_id", "revision", "division", "agreement_id", "source_as_of")
        },
        "generation": saved["generation"],
        "source_fresh": _is_fresh(dossier, now),
        "updated_at": saved["updated_at"],
        "age_seconds": max(0, int(age.total_seconds())),
        "current_run": _case_run(s, team, saved["current_run_id"]),
        "current_disposition": _current_disposition(s, team, saved),
        "assignment": saved["assignment"],
        "downstream": downstream_view(saved, saved["downstream"]) if saved["downstream"] else None,
    }


def _history_rows(s: "WorkflowRuntime", team: str, kind: str, acr_id: str) -> list[str]:
    prefix = acr_id + ":"
    return s.store.keys(kind, team, HISTORY_LIMIT + 1, prefix=prefix)


def _snapshot(s: "WorkflowRuntime", team: str, saved: dict[str, Any]) -> CaseSnapshot:
    acr_id = saved["dossier"]["acr_id"]
    rows = _history_rows(s, team, "finance_history", acr_id)
    history = []
    for key in rows[:HISTORY_LIMIT]:
        entry = s.get("finance_history", key, team)
        run_id = entry.pop("run_id")
        historical_disposition = entry.pop("disposition")
        history.append(
            {
                **entry,
                "run": _case_run(s, team, run_id),
                "disposition": (
                    {**historical_disposition, "current": False} if historical_disposition else None
                ),
            }
        )
    assignments = _history_rows(s, team, "finance_assignment", acr_id)
    return CaseSnapshot.model_validate(
        {
            **_summary(s, team, saved),
            "dossier": saved["dossier"],
            "history": history,
            "history_truncated": len(rows) > HISTORY_LIMIT,
            "assignment_history": [
                s.get("finance_assignment", assignment, team)
                for assignment in assignments[:HISTORY_LIMIT]
            ],
            "assignment_history_truncated": len(assignments) > HISTORY_LIMIT,
            "policy_disclaimer": DISCLAIMER,
            "sla": "not_configured",
            "risk": "not_configured",
        }
    )


def list_cases(s: "WorkflowRuntime", team: str, subject: str) -> CaseList:
    with s.lock:
        authorize(s, team, subject, "read")
        return CaseList(
            cases=[
                CaseSummary.model_validate(_summary(s, team, item))
                for item in s.items("finance_case", team, CASE_LIMIT)
            ]
        )


def read_case(s: "WorkflowRuntime", team: str, subject: str, acr_id: str) -> CaseSnapshot:
    with s.lock:
        authorize(s, team, subject, "read")
        saved = case(s, team, acr_id)
        authorize(s, team, subject, "read", saved["dossier"]["division"])
        return _snapshot(s, team, saved)


def intent(
    s: "WorkflowRuntime", team: str, subject: str, action: str, target: str, body: RequestIntent
) -> tuple[str, str, dict[str, Any] | None]:
    key = digest([action, subject, body.request_key])
    fingerprint = digest([target, body.model_dump(exclude={"request_key"})])
    saved = s.get("finance_intent", key, team, required=False)
    if saved and saved["fingerprint"] != fingerprint:
        raise Denied("idempotency_conflict", "Use a new request key for changed inputs.", 409)
    return key, fingerprint, saved["result"] if saved else None


def save_intent(
    s: "WorkflowRuntime", team: str, key: str, fingerprint: str, result: dict[str, Any]
) -> None:
    s._insert("finance_intent", key, team, {"fingerprint": fingerprint, "result": result})


def normalize_case_update(acr_id: str, body: CaseUpdate) -> None:
    from . import finance_domain as domain

    dossier = body.dossier
    try:
        check_payload(domain.dossier_fields(), dossier)
        SourceDossier.model_validate(dossier)
        if dossier["acr_id"] != acr_id:
            raise ValueError("Identity mismatch.")
    except (ValueError, TypeError, KeyError, RecursionError):
        raise Denied(
            "finance_invalid_dossier", "Use a bounded dossier matching the case ID."
        ) from None


def _replay_snapshot(
    s: "WorkflowRuntime", team: str, acr_id: str, original: dict[str, Any]
) -> CaseSnapshot:
    current = case(s, team, acr_id)
    prior = CaseSnapshot.model_validate(
        {"assignment_history": [], "assignment_history_truncated": False, **original}
    ).model_dump()
    prior["source_fresh"] = _is_fresh(prior["dossier"], s.clock())
    if prior["current_run"] is not None and (
        prior["generation"] != current["generation"]
        or prior["current_run"]["run_id"] != current["current_run_id"]
    ):
        prior["current_run"] = None
    if prior["current_disposition"] is not None:
        prior["current_disposition"]["current"] = disposition_current(
            s, team, {**prior["current_disposition"], "current": True}
        )
    if prior["downstream"] is not None:
        prior["downstream"] = downstream_view(current, prior["downstream"])
    return CaseSnapshot.model_validate(prior)


def update_case(
    s: "WorkflowRuntime", team: str, subject: str, acr_id: str, body: CaseUpdate
) -> CaseSnapshot:
    with transaction(s):
        authorize(s, team, subject, "submit")
        normalize_case_update(acr_id, body)
        authorize(s, team, subject, "submit", body.dossier["division"])
        key, fingerprint, prior = intent(s, team, subject, "source", acr_id, body)
        if prior is not None:
            return _replay_snapshot(s, team, acr_id, prior)
        saved = s.get("finance_case", acr_id, team, required=False)
        actual_generation = saved["generation"] if saved else 0
        if body.expected_generation != actual_generation:
            raise Denied("finance_case_conflict", "Reload the current case generation.", 409)
        dossier_hash = digest(body.dossier)
        if saved is None or saved["dossier_digest"] != dossier_hash:
            if actual_generation >= MAX_SEQUENCE or (
                saved is None and len(s.items("finance_case", team, CASE_LIMIT)) >= CASE_LIMIT
            ):
                raise Denied(
                    "finance_case_limit", "The local workspace case limit was reached.", 409
                )
            now = s.clock()
            if saved is not None:
                if body.dossier["revision"] < saved["dossier"]["revision"]:
                    raise Denied(
                        "finance_revision_conflict", "The source revision moved back.", 409
                    )
                if not body.reason or not body.reason.strip():
                    raise Denied(
                        "finance_reason_required", "Give a reason for the changed source facts."
                    )
                _archive(s, team, saved, now, body.reason)
            replacement = {
                "dossier": body.dossier,
                "dossier_digest": dossier_hash,
                "generation": actual_generation + 1,
                "updated_at": now,
                "current_run_id": None,
                "current_disposition": None,
                "assignment": saved["assignment"] if saved else None,
                "downstream": saved["downstream"] if saved else None,
            }
            s._insert("finance_source", f"{acr_id}:{actual_generation + 1}", team, replacement)
            write(s, team, "finance_case", acr_id, replacement)
            saved = replacement
        snapshot = _snapshot(s, team, saved)
        save_intent(s, team, key, fingerprint, snapshot.model_dump())
        return snapshot


def assign(
    s: "WorkflowRuntime", team: str, subject: str, acr_id: str, body: CaseAssignment
) -> CaseSnapshot:
    with transaction(s):
        authorize(s, team, subject, "finance_assign")
        saved = case(s, team, acr_id)
        division = saved["dossier"]["division"]
        authorize(s, team, subject, "finance_assign", division)
        key, fingerprint, prior = intent(s, team, subject, "assignment", acr_id, body)
        if prior is not None:
            return _replay_snapshot(s, team, acr_id, prior)
        if body.expected_generation != saved["generation"]:
            raise Denied("finance_case_conflict", "Reload the current case generation.", 409)
        authorize(s, team, body.assignee, "submit", division)
        if saved["assignment"] is None or saved["assignment"]["assignee"] != body.assignee:
            assignment = Assignment(
                assignee=body.assignee, assigned_by=subject, assigned_at=s.clock()
            ).model_dump()
            s._insert("finance_assignment", f"{acr_id}:{uuid4().hex}", team, assignment)
            saved["assignment"] = assignment
            write(s, team, "finance_case", acr_id, saved)
        snapshot = _snapshot(s, team, saved)
        save_intent(s, team, key, fingerprint, snapshot.model_dump())
        return snapshot


def _verified_disposition(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], metadata: dict[str, Any]
) -> dict[str, Any]:
    result = s.view(team, run["id"])["result"]
    review = reviews.record(s, team, metadata["review_id"])
    decision = review["decision"]
    try:
        approved = reviews.approved_fields(s, team, run, review)
    except Denied:
        raise run_error() from None
    if (
        run["status"] != "completed"
        or not result
        or result["review"] != "approved"
        or review["status"] != "approved"
        or decision["decision"] != "approve"
        or decision["id"] != metadata["decision_id"]
        or review["packet_digest"] != metadata["packet_digest"]
        or digest(result["fields"]) != metadata["result_digest"]
        or digest(approved) != metadata["result_digest"]
        or result["fields"]["recommendation"] != metadata["recommendation"]
        or run["finished_at"] != metadata["published_at"]
        or metadata["generation"] != bound(run)["generation"]
    ):
        raise run_error()
    receipt_id = run["receipts"].get(review["packet"]["node_id"])
    if receipt_id is None:
        raise run_error()
    receipt = s.receipt(team, run["id"], receipt_id)
    if receipt["operation_id"] != "review" or receipt["payload"] != {
        "review_id": metadata["review_id"],
        "packet_digest": metadata["packet_digest"],
        "decision_id": metadata["decision_id"],
        "outcome": "approved",
    }:
        raise run_error()
    return review


def _consumable(
    s: "WorkflowRuntime", team: str, run: dict[str, Any], metadata: dict[str, Any]
) -> dict[str, Any]:
    review = _verified_disposition(s, team, run, metadata)
    saved = eligible(s, team, run, reviewer=review["decision"]["reviewer"], disposition=True)
    if saved["current_disposition"] != metadata:
        raise run_error()
    release = s.release(team, run["release_id"])
    for operation in release["material"]["operations"].values():
        s._assert_approved(team, Operation.model_validate(operation))
    return review


def disposition_current(s: "WorkflowRuntime", team: str, metadata: dict[str, Any]) -> bool:
    try:
        _consumable(s, team, s.get("run", metadata["run_id"], team), metadata)
    except Denied:
        return False
    return True


def consume(
    s: "WorkflowRuntime", team: str, subject: str, run_id: str, body: RequestIntent
) -> Claim:
    with transaction(s):
        authorize(s, team, subject, "submit")
        key, fingerprint, prior = intent(s, team, subject, "claim", run_id, body)
        if prior is not None:
            disposition = s.get("finance_disposition", run_id, team)
            exact_claim = s.get("finance_claim", run_id, team)
            if prior != exact_claim:
                raise run_error()
            run = s.get("run", run_id, team)
            _verified_disposition(s, team, run, disposition)
            return Claim.model_validate(
                {**prior, "current": disposition_current(s, team, disposition)}
            )
        run = s.get("run", run_id, team)
        metadata = s.get("finance_disposition", run_id, team, required=False)
        if metadata is None:
            raise Denied(
                "finance_claim_unavailable", "No approved business disposition is available.", 409
            )
        binding = bound(run)
        authorize(s, team, subject, "submit", binding["division"])
        _consumable(s, team, run, metadata)
        saved = s.get("finance_claim", run_id, team, required=False)
        if saved is None:
            saved = {
                **{
                    k: metadata[k]
                    for k in (
                        "run_id",
                        "generation",
                        "review_id",
                        "decision_id",
                        "packet_digest",
                        "result_digest",
                        "recommendation",
                    )
                },
                "claim_id": "clm_" + uuid4().hex[:24],
                "acr_id": binding["acr_id"],
                "release_id": run["release_id"],
                "fields": run["result"]["fields"],
                "claimed_at": s.clock(),
                "current": True,
                "synthetic": True,
            }
            s._insert("finance_claim", run_id, team, saved)
        claim = Claim.model_validate(saved)
        save_intent(s, team, key, fingerprint, claim.model_dump())
        return claim
