import { wireFloat } from "./canonical.js";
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
    /** Set when a standby refused the request and named how long to wait before repeating. */
    retryAfterSeconds;
    /** Informational only. A caller must separately choose and verify a new release. */
    replacementId;
    replacementVersion;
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
    if (recovery && (error.outcome === "rejected" || error.outcome === "not_sent"))
        error.outcome = "unknown";
}
const statusCodes = {
    401: ["session_expired"],
    403: [
        "origin_denied",
        "permission_denied",
        "content_not_permitted",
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
    404: ["unavailable", "certification_type_unknown"],
    409: [
        "review_integrity",
        "review_expired",
        "review_evidence_stale",
        "review_evidence_mismatch",
        "origin_unknown",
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
        "authoring_surface_mismatch",
        "authoring_surface_unknown",
        "release_unavailable",
        "release_inactive",
        "release_declined",
        "release_retired",
        "certification_required",
        "certification_provisional_refused",
        "release_state",
        "author_unknown",
        "request_integrity",
        "idempotency_conflict",
        "request_abandoned",
        "request_retained",
        "durable_required",
        "queue_full",
        "step_in_flight",
        "operation_conflict",
    ],
    410: ["cursor_expired"],
    413: ["request_too_large"],
    429: ["request_rate_limited", "case_run_limited", "api_rate_limited"],
    422: [
        "certification_invalid",
        "decline_reason_required",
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
    "outcome_unknown",
    "rule_approval_mismatch",
];
statusCodes[422] = [
    ...statusCodes[422],
    ...logicAdmissionCodes,
    "unsupported_evaluator",
];
statusCodes[503] = ["evaluation_deadline", "not_writer"];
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
    "case_artifacts_unavailable",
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
    // A standby refuses before any change; the client waits and repeats the request.
    "not_writer",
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
    "request_rate_limited",
    "case_run_limited",
    "api_rate_limited",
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
    "authoring_surface_mismatch",
    "authoring_surface_unknown",
    "release_unavailable",
    "release_inactive",
    "release_declined",
    "release_retired",
    "decline_reason_required",
    "certification_invalid",
    "certification_required",
    "certification_provisional_refused",
    "certification_type_unknown",
    "release_state",
    "author_unknown",
    "idempotency_conflict",
    "request_abandoned",
    "durable_required",
    "queue_full",
    "review_expired",
    "review_evidence_stale",
    "review_evidence_mismatch",
    "review_superseded",
    "review_source_unverified",
    "review_conflict",
    "review_not_waiting",
    "uncertified_workflow",
    "pricing_cases_unavailable",
    "pricing_evidence_unavailable",
    "logic_conflict",
    "logic_integrity",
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
// Store refusals (lane 7B2, AR-26). A route may meet either after a commit, so a write that
// receives one has an unknown outcome.
statusCodes[409] = [...statusCodes[409], "shape_unsupported"];
statusCodes[422] = [...statusCodes[422], "body_refused"];
export const refusalStatusCodes = Object.freeze(statusCodes);
// These codes have first-send semantics only on caller routes. Keep the shared
// refusal table unchanged for authoring, reviews and other writes.
const callerDenials = {
    401: ["sign_in_required", "token_invalid"],
    403: [
        "application_not_registered",
        "application_workflow_denied",
        "caller_blocked",
        "host_denied",
        "role_required",
    ],
};
const pricingDenials = [
    "pricing_release_mismatch",
    "pricing_v2_unavailable",
    "pricing_v2_release_invalid",
    "request_key_reused",
];
function callerOutcome(path, status, code) {
    if (!path || typeof code !== "string")
        return;
    if (callerDenials[status]?.includes(code))
        return "rejected";
    if (path === "/submissions" && status === 409 && code === "pricing_v2_admission_only")
        return "rejected";
    const pricing = "/pricing-review/v2/requests";
    if (path !== pricing && !path.startsWith(pricing + "/"))
        return;
    if (status === 409 && pricingDenials.includes(code))
        return "rejected";
    // Only submission requires a configured source, checked before admission.
    // markRecovery preserves uncertainty about any earlier attempt with this key.
    if (status === 503 && code === "pricing_source_unavailable")
        return path === pricing ? "rejected" : "unknown";
    if (status === 409 && code === "pricing_result_unavailable")
        return "unknown";
}
export function invalidRequest(message, field) {
    return new StudioRequestError(message, undefined, undefined, "invalid_request", "not_sent", field);
}
export function responseError(status, detail, readOnly, knownFields, knownNodes, callerPath) {
    const body = detail && typeof detail === "object" && !Array.isArray(detail)
        ? detail
        : {};
    const caller = callerOutcome(callerPath, status, body.code);
    const code = typeof body.code === "string" && (caller || statusCodes[status]?.includes(body.code))
        ? body.code
        : "request_failed";
    const outcome = readOnly
        ? "read_only"
        : caller ?? (admissionCodes.has(code) ? "rejected" : "unknown");
    const field = typeof body.field === "string" && knownFields.has(body.field)
        ? body.field
        : undefined;
    const node = typeof body.node_id === "string" && knownNodes.has(body.node_id)
        ? body.node_id
        : undefined;
    let message = "Studio request failed.";
    if (code === "request_retained") {
        message =
            "An earlier request was accepted with this key. Its run is unavailable and the key is closed.";
    }
    else if (outcome === "unknown") {
        message = "Studio request failed. Inspect history before retrying.";
    }
    const error = new StudioRequestError(message, status, undefined, code, outcome, field, node);
    const { replacement_id: id, replacement_version: version } = body;
    if ((callerPath === "/submissions" || callerPath === "/pricing-review/v2/requests") &&
        ["release_inactive", "release_declined", "release_retired"].includes(code) &&
        typeof id === "string" &&
        /^rel_[a-f0-9]{24}$/.exec(id)?.[0] === id &&
        typeof version === "number" &&
        Number.isSafeInteger(version) &&
        version > 0 &&
        !wireFloat(body, "replacement_version")) {
        error.replacementId = id;
        error.replacementVersion = version;
    }
    return error;
}
