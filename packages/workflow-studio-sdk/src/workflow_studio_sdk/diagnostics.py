"""Allowlisted run inspection for CLI output and redacted diagnostic files."""

from .bound_workflow import _check_release_identity
from .client import Client

_REASON_CODES = {
    "checkpoint_integrity",
    "checkpoint_limit",
    "checkpoint_scope",
    "condition_type",
    "customer_unavailable",
    "draft_authority",
    "empty_result",
    "evidence_integrity",
    "execution_incomplete",
    "execution_unavailable",
    "invalid_binding",
    "invalid_projection",
    "operation_revoked",
    "outcome_unknown",
    "permission_denied",
    "recovery_limit",
    "release_integrity",
    "release_unavailable",
    "retry_limit",
    "review_denied",
    "review_evidence_stale",
    "review_expired",
    "review_integrity",
    "step_denied",
    "step_in_flight",
    "unavailable",
    "worker_fenced",
}
_NEXT_ACTIONS = {
    "queued": "Observe the existing run.",
    "running": "Observe the existing run.",
    "recovering": "Observe the existing run while the worker recovers.",
    "awaiting_review": "Open the recorded review for an authorized independent reviewer.",
    "completed": "Inspect the published receipt.",
    "blocked": "Inspect the retained evidence before taking further action.",
    "rejected": "Inspect the recorded review decision.",
}


def inspect_diagnostics(client: Client, run_id: str) -> dict[str, object]:
    run = client.get_run(run_id)
    contract = client.get_release_contract(run.release_id)
    _check_release_identity(contract, run)
    nodes = {node.id for node in contract.release.material.spec.nodes}
    current = run.execution.next_node if run.execution else None
    if current not in nodes or run.status in ("blocked", "completed", "rejected"):
        current = next(
            (step.node_id for step in reversed(run.steps) if step.node_id in nodes), None
        )
    reason = None
    if run.reason is not None:
        reason = run.reason.code if run.reason.code in _REASON_CODES else "unrecognized"
    return {
        "schema_version": 1,
        "run_id": run.id,
        "workflow_id": contract.release.workflow_id,
        "release_id": run.release_id,
        "release_version": run.version,
        "release_digest": run.release_digest,
        "status": run.status,
        "step_id": current,
        "reason_code": reason,
        "receipts": {node: run.receipts[node] for node in sorted(nodes & run.receipts.keys())},
        "review_id": run.approval.review_id if run.approval else None,
        "review_status": run.approval.status if run.approval else None,
        "next_action": _NEXT_ACTIONS[run.status],
    }


def format_inspection(report: dict[str, object]) -> str:
    lines = [
        f"Run {report['run_id']} · {report['status']}",
        f"Workflow {report['workflow_id']}",
        f"Release {report['release_id']} · version {report['release_version']}",
        f"Digest {report['release_digest']}",
    ]
    if report["step_id"]:
        lines.append(f"Step {report['step_id']}")
    if report["reason_code"]:
        lines.append(f"Reason code {report['reason_code']}")
    if report["review_id"]:
        lines.append(f"Review {report['review_id']} · {report['review_status']}")
    receipts = report["receipts"]
    assert isinstance(receipts, dict)
    lines.extend(f"Receipt {node} · {receipt}" for node, receipt in receipts.items())
    lines.append(str(report["next_action"]))
    return "\n".join(lines)
