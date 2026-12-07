export class StudioRequestError extends Error {
    statusCode;
    requestKey;
    code;
    outcome;
    field;
    nodeId;
    constructor(message, statusCode, requestKey, code = "invalid_response", outcome = "unknown", field, nodeId) {
        super(message);
        this.statusCode = statusCode;
        this.requestKey = requestKey;
        this.code = code;
        this.outcome = outcome;
        this.field = field;
        this.nodeId = nodeId;
        this.name = "StudioRequestError";
    }
}
export class StudioObservationAborted extends Error {
    runId;
    constructor(runId) {
        super("Observation stopped. The Studio run is still available.");
        this.runId = runId;
        this.name = "StudioObservationAborted";
    }
}
export function markRecovery(error, recovery) {
    if (recovery && error.outcome === "rejected")
        error.outcome = "unknown";
}
const statusCodes = {
    401: ["session_expired"],
    403: [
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
        "unavailable",
    ],
    404: ["unavailable"],
    409: [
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
    ],
    410: ["cursor_expired"],
    413: ["request_too_large"],
    422: [
        "invalid_cursor",
        "invalid_request",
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
    ],
    500: ["service_unavailable"],
};
statusCodes[403] = [...statusCodes[403], "finance_role_denied"];
statusCodes[404] = [...statusCodes[404], "finance_case_unregistered"];
statusCodes[409] = [
    ...statusCodes[409],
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
];
statusCodes[422] = [
    ...statusCodes[422],
    "finance_invalid_dossier",
    "finance_reason_required",
];
statusCodes[410] = [...statusCodes[410], "finance_cursor_expired"];
const logicAdmissionCodes = [
    "logic_mismatch",
    "logic_scope",
    "invalid_definition",
    "invalid_cases",
    "invalid_case_reason",
    "case_reason_required",
    "decision_defect",
    "analysis_acknowledgement",
    "case_failure",
    "case_coverage",
    "logic_unpublished",
    "logic_route_required",
    "invalid_expression",
    "type_mismatch",
];
statusCodes[403] = [...statusCodes[403], "logic_scope"];
statusCodes[409] = [
    ...statusCodes[409],
    "logic_conflict",
    "logic_integrity",
    "child_integrity",
    "child_rejected",
    "child_blocked",
    "extension_integrity",
    "reconcile_conflict",
    "outcome_unknown",
    "rule_approval_mismatch",
];
statusCodes[422] = [
    ...statusCodes[422],
    ...logicAdmissionCodes,
    "unsupported_evaluator",
    "extension_input",
];
statusCodes[503] = ["evaluation_deadline", "extension_unavailable"];
const pricingConflicts = [
    "pricing_cases_required",
    "pricing_cases_failing",
    "pricing_results_changed",
    "pricing_summary_changed",
    "pricing_rehearsal_failed",
    "operation_revoked",
];
statusCodes[404] = [...statusCodes[404], "pricing_cases_unavailable", "pricing_evidence_unavailable"];
statusCodes[409] = [...statusCodes[409], ...pricingConflicts];
// Every other certified type reports the same refusals under one fixed prefix.
const typeConflicts = [
    "type_cases_required",
    "type_cases_failing",
    "type_results_changed",
    "type_summary_changed",
    "type_rehearsal_failed",
    "certified_type_changed",
    "rule_unapproved",
];
const typeRejected = [
    ...typeConflicts,
    "type_cases_unavailable",
    "type_evidence_unavailable",
    "type_invalid_cases",
    "invalid_variant",
];
// A type that cannot be resolved is also reported when a saved release is read back, which
// can follow a committed write, so it is never counted as a clean refusal.
statusCodes[404] = [
    ...statusCodes[404],
    "type_cases_unavailable",
    "type_evidence_unavailable",
    "certified_type_unavailable",
];
statusCodes[409] = [...statusCodes[409], ...typeConflicts];
statusCodes[422] = [
    ...statusCodes[422],
    "type_invalid_cases",
    "invalid_variant",
    "certified_type_unavailable",
];
const admissionCodes = new Set([
    ...pricingConflicts,
    ...typeRejected,
    ...logicAdmissionCodes,
    "session_expired",
    "origin_denied",
    "permission_denied",
    "access_revoked",
    "independent_approver_required",
    "independent_activator_required",
    "csrf_denied",
    "fixture_sign_in_denied",
    "independent_reviewer",
    "request_too_large",
    "invalid_request",
    "reserved_operation",
    "invalid_import",
    "invalid_workflow",
    "invalid_inputs",
    "workflow_mismatch",
    "operation_exists",
    "operation_conflict",
    "catalog_limit",
    "workflow_exists",
    "draft_conflict",
    "release_unavailable",
    "release_inactive",
    "release_state",
    "author_unknown",
    "idempotency_conflict",
    "durable_required",
    "queue_full",
    "review_expired",
    "review_evidence_stale",
    "review_superseded",
    "review_source_unverified",
    "review_conflict",
    "review_not_waiting",
    "uncertified_workflow",
    "pricing_cases_unavailable",
    "pricing_evidence_unavailable",
    "logic_conflict",
    "logic_integrity",
    "reconcile_conflict",
    "rule_approval_mismatch",
    "evaluation_deadline",
]);
statusCodes[409] = [
    ...statusCodes[409],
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
];
for (const values of Object.values(statusCodes)) {
    Object.freeze(values);
    for (const code of values) {
        if (code.startsWith("finance_") ||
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
            ].includes(code))
            admissionCodes.add(code);
    }
}
export const refusalStatusCodes = Object.freeze(statusCodes);
export function invalidRequest(message, field) {
    return new StudioRequestError(message, undefined, undefined, "invalid_request", "not_sent", field);
}
export function responseError(status, detail, readOnly, knownFields, knownNodes) {
    const body = detail && typeof detail === "object" && !Array.isArray(detail)
        ? detail
        : {};
    const code = typeof body.code === "string" && statusCodes[status]?.includes(body.code)
        ? body.code
        : "request_failed";
    const outcome = readOnly
        ? "read_only"
        : admissionCodes.has(code)
            ? "rejected"
            : "unknown";
    const field = typeof body.field === "string" && knownFields.has(body.field)
        ? body.field
        : undefined;
    const node = typeof body.node_id === "string" && knownNodes.has(body.node_id)
        ? body.node_id
        : undefined;
    const message = outcome === "unknown"
        ? "Studio request failed. Inspect history before retrying."
        : "Studio request failed.";
    return new StudioRequestError(message, status, undefined, code, outcome, field, node);
}
