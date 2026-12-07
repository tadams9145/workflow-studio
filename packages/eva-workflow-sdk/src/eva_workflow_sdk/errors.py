"""Diagnostics use SDK-owned text and a closed set of service error codes."""

from typing import Any, Literal

RequestOutcome = Literal["read_only", "not_sent", "rejected", "unknown"]

_CODES_BY_STATUS = {
    401: {"session_expired"},
    403: {
        "origin_denied",
        "permission_denied",
        "access_revoked",
        "independent_approver_required",
        "independent_activator_required",
        "independent_publisher_required",
        "csrf_denied",
        "fixture_sign_in_denied",
        "independent_reviewer",
        "step_denied",
        "operation_revoked",
        "draft_authority",
        "review_denied",
        "checkpoint_scope",
        "worker_fenced",
        "uncertified_workflow",
        "logic_scope",
        "unavailable",
    },
    404: {"unavailable"},
    409: {
        "review_integrity",
        "review_expired",
        "review_evidence_stale",
        "review_superseded",
        "review_source_unverified",
        "step_denied",
        "review_conflict",
        "review_not_waiting",
        "review_denied",
        "checkpoint_integrity",
        "integrity_failed",
        "release_integrity",
        "worker_fenced",
        "evidence_integrity",
        "event_integrity",
        "operation_exists",
        "catalog_limit",
        "workflow_exists",
        "draft_conflict",
        "release_unavailable",
        "release_inactive",
        "release_state",
        "author_unknown",
        "request_integrity",
        "idempotency_conflict",
        "durable_required",
        "queue_full",
        "step_in_flight",
        "operation_conflict",
        "logic_conflict",
        "logic_integrity",
        "child_integrity",
        "child_rejected",
        "child_blocked",
        "extension_integrity",
        "reconcile_conflict",
        "outcome_unknown",
        "rule_approval_mismatch",
    },
    410: {"cursor_expired"},
    413: {"request_too_large"},
    422: {
        "invalid_request",
        "invalid_cursor",
        "reserved_operation",
        "invalid_import",
        "invalid_workflow",
        "invalid_inputs",
        "retry_limit",
        "invalid_binding",
        "invalid_projection",
        "execution_unavailable",
        "condition_type",
        "empty_result",
        "outcome_unknown",
        "checkpoint_limit",
        "workflow_mismatch",
        "logic_mismatch",
        "logic_scope",
        "invalid_definition",
        "invalid_case_reason",
        "case_reason_required",
        "decision_defect",
        "analysis_acknowledgement",
        "case_failure",
        "case_coverage",
        "logic_unpublished",
        "logic_route_required",
        "unsupported_evaluator",
        "extension_input",
        "invalid_expression",
        "type_mismatch",
    },
    500: {"service_unavailable"},
    503: {"evaluation_deadline", "extension_unavailable"},
}

# Closed synthetic Finance diagnostics; never echo source/document text.
_CODES_BY_STATUS[403].update(["finance_role_denied"])
_CODES_BY_STATUS[404].update(["finance_case_unregistered"])
_CODES_BY_STATUS[409].update(
    [
        "finance_case_superseded",
        "finance_case_conflict",
        "finance_revision_conflict",
        "finance_release_untrusted",
        "finance_run_integrity",
        "finance_claim_unavailable",
        "finance_case_limit",
        "finance_event_conflict",
        "finance_event_gap",
        "finance_event_transition",
        "finance_event_revision",
        "finance_event_time",
    ]
)
_CODES_BY_STATUS[422].update(["finance_invalid_dossier", "finance_reason_required"])
_CODES_BY_STATUS[410].update(["finance_cursor_expired"])

_PRICING_CONFLICTS = {
    "pricing_cases_required",
    "pricing_cases_failing",
    "pricing_results_changed",
    "pricing_summary_changed",
    "pricing_rehearsal_failed",
    "operation_revoked",
}
_CODES_BY_STATUS[404].update({"pricing_cases_unavailable", "pricing_evidence_unavailable"})
_CODES_BY_STATUS[409].update(_PRICING_CONFLICTS)
_CODES_BY_STATUS[422].add("invalid_cases")

# Every other certified type reports the same refusals under one fixed prefix.
_TYPE_CONFLICTS = {
    "type_cases_required",
    "type_cases_failing",
    "type_results_changed",
    "type_summary_changed",
    "type_rehearsal_failed",
    "certified_type_changed",
    "rule_unapproved",
}
_TYPE_REJECTED = {
    *_TYPE_CONFLICTS,
    "type_cases_unavailable",
    "type_evidence_unavailable",
    "type_invalid_cases",
    "invalid_variant",
}
# A type that cannot be resolved is also reported when a saved release is read back, which
# can follow a committed write, so it is never counted as a clean refusal.
_CODES_BY_STATUS[404].update(
    {"type_cases_unavailable", "type_evidence_unavailable", "certified_type_unavailable"}
)
_CODES_BY_STATUS[409].update(_TYPE_CONFLICTS)
_CODES_BY_STATUS[422].update(
    {"type_invalid_cases", "invalid_variant", "certified_type_unavailable"}
)

_REJECTED = {
    *_PRICING_CONFLICTS,
    *_TYPE_REJECTED,
    "invalid_cases",
    "origin_denied",
    "request_too_large",
    "session_expired",
    "csrf_denied",
    "permission_denied",
    "access_revoked",
    "independent_approver_required",
    "independent_activator_required",
    "fixture_sign_in_denied",
    "independent_reviewer",
    "invalid_request",
    "reserved_operation",
    "operation_exists",
    "operation_conflict",
    "invalid_import",
    "invalid_workflow",
    "workflow_exists",
    "draft_conflict",
    "invalid_inputs",
    "idempotency_conflict",
    "durable_required",
    "queue_full",
    "workflow_mismatch",
    "review_expired",
    "review_evidence_stale",
    "review_superseded",
    "review_source_unverified",
    "review_conflict",
    "review_not_waiting",
    "release_inactive",
    "release_unavailable",
    "release_state",
    "author_unknown",
    "catalog_limit",
    "uncertified_workflow",
    "pricing_cases_unavailable",
    "pricing_evidence_unavailable",
    "logic_mismatch",
    "logic_scope",
    "invalid_definition",
    "invalid_case_reason",
    "case_reason_required",
    "decision_defect",
    "analysis_acknowledgement",
    "case_failure",
    "case_coverage",
    "logic_unpublished",
    "logic_conflict",
    "logic_integrity",
    "logic_route_required",
    "invalid_expression",
    "type_mismatch",
    "evaluation_deadline",
    "reconcile_conflict",
    "rule_approval_mismatch",
}

_REJECTED.update(
    [
        "finance_role_denied",
        "finance_case_unregistered",
        "finance_case_superseded",
        "finance_case_conflict",
        "finance_revision_conflict",
        "finance_release_untrusted",
        "finance_run_integrity",
        "finance_claim_unavailable",
        "finance_case_limit",
        "finance_event_conflict",
        "finance_event_gap",
        "finance_event_transition",
        "finance_event_revision",
        "finance_event_time",
        "finance_invalid_dossier",
        "finance_reason_required",
        "finance_cursor_expired",
    ]
)

_CODES_BY_STATUS[409].update(
    [
        "invalid_dossier",
        "invalid_source_time",
        "incomplete_source",
        "stale_source",
        "future_source",
        "missing_facts",
        "conflicting_source",
        "unsupported_document",
        "unsupported_policy",
        "unsupported_change",
        "unsupported_unit",
        "unsupported_currency",
        "unsupported_opa",
        "unsupported_amount",
    ]
)
_REJECTED.update(
    [
        "invalid_dossier",
        "invalid_source_time",
        "incomplete_source",
        "stale_source",
        "future_source",
        "missing_facts",
        "conflicting_source",
        "unsupported_document",
        "unsupported_policy",
        "unsupported_change",
        "unsupported_unit",
        "unsupported_currency",
        "unsupported_opa",
        "unsupported_amount",
    ]
)

_MESSAGES = {
    "session_expired": "Open a new Studio session, then inspect the saved records.",
    "csrf_denied": "Open a new Studio session before submitting a change.",
    "permission_denied": "Check the permissions for this Studio session.",
    "independent_reviewer": "An authorized independent reviewer must decide this review.",
    "fixture_sign_in_denied": "Use a current local fixture access code.",
    "unavailable": "The requested item is unavailable in this workspace.",
    "invalid_cursor": "Use the cursor for this run from a saved event page.",
    "cursor_expired": "Read the current run, then explicitly restart from the retained events.",
    "invalid_request": "Check the request fields and their types.",
    "invalid_inputs": "Check the inputs against the release schema.",
    "invalid_projection": "The mapped result exceeds its schema or payload bounds.",
    "invalid_workflow": "Validate the workflow and resolve its reported issues.",
    # Rejected: the server returns the saved run for an exact retry of an accepted request,
    # and otherwise refuses before it writes a run, request or request-ownership record.
    "release_inactive": (
        "This version, or a version it uses, is not active. Ask a release owner to check it."
    ),
    "draft_conflict": "Read the latest saved draft before editing it again.",
    "uncertified_workflow": (
        "This role can build certified workflow types only. "
        "Choose a certified type, or ask a developer."
    ),
    "certified_type_unavailable": "This workflow's certified type is not offered in this Studio.",
    "certified_type_changed": (
        "This workflow belongs to a certified type. Keep that type when you save or import it."
    ),
    "rule_unapproved": "A rule this workflow uses has not been approved by a second person.",
    "type_cases_required": (
        "Run this workflow's example cases and confirm its summary before submitting it."
    ),
    "type_evidence_unavailable": (
        "This version has no stored case evidence, so it cannot be activated."
    ),
    "idempotency_conflict": "Inspect the request already associated with this key.",
    "review_conflict": "Inspect the existing review and its decision.",
    "review_expired": "Inspect the current review status before proceeding.",
    "review_not_waiting": "Inspect the existing review and its run.",
    "queue_full": "The local Studio queue has reached its limit.",
}

_UNKNOWN = "The write outcome is unknown. Inspect saved records before taking further action."


class StudioRequestError(RuntimeError):
    """A bounded diagnostic. An explicit replay must retain the original body and key."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "invalid_response",
        outcome: RequestOutcome = "read_only",
        node_id: str | None = None,
        field: str | None = None,
        request_key: str | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.outcome = outcome
        self.node_id = node_id
        self.field = field
        self.request_key = request_key

    def mark_dispatched(self) -> None:
        if self.outcome == "read_only":
            self.outcome = "unknown"
            self.message = f"{self.message} {_UNKNOWN}"
            self.args = (self.message,)

    def _mark_recovery(self, recovery: bool) -> None:
        if recovery and self.outcome == "rejected":
            self.outcome = "unknown"


class StudioWaitTimeout(TimeoutError):
    """Observation stopped while the accepted run remains available."""

    def __init__(self, run_id: str):
        super().__init__(
            "Waiting timed out. Inspect the existing run; do not submit a replacement."
        )
        self.run_id = run_id


def _diagnostic(
    status: int,
    body: Any,
    *,
    write: bool,
    fields: set[str],
    nodes: set[str],
) -> StudioRequestError:
    code = body.get("code") if type(body) is dict else None
    if type(code) is not str or code not in _CODES_BY_STATUS.get(status, ()):
        code = "request_failed"
    message = _MESSAGES.get(code, "Studio request failed.")
    field = body.get("field") if code != "request_failed" else None
    node = body.get("node_id") if code != "request_failed" else None
    error = StudioRequestError(
        message,
        status_code=status,
        code=code,
        field=field if type(field) is str and field in fields else None,
        node_id=node if type(node) is str and node in nodes else None,
    )
    if write:
        if code in _REJECTED:
            error.outcome = "rejected"
        else:
            error.mark_dispatched()
    return error
