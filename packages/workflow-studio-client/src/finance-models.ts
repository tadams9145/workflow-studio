/** Bounded response shapes for the synthetic Finance API. */
import { canonicalJson, wireFloat } from "./canonical.js";
import { matches } from "./release-contract.js";
import { isWireTimestamp, runStatus } from "./wire.js";

export type JsonRecord = Record<string, unknown>;
export type Validator = (
  value: unknown,
  parent?: object,
  key?: string,
) => boolean;

export const acrIdPattern = /^ACR-[0-9]{1,24}$/;
const agreementId = patterned(/^AGR-[0-9]{1,24}$/);
const runId = patterned(/^run_[a-f0-9]{24}$/);
const releaseId = patterned(/^rel_[a-f0-9]{24}$/);
const reviewId = patterned(/^rev_[a-f0-9]{24}$/);
const decisionId = patterned(/^dec_[a-f0-9]{24}$/);
const digest = patterned(/^[a-f0-9]{64}$/);
// A local demo name or a hosted sign-in's canonical object ID.
const subject = patterned(
  /^(?:[a-z][a-z0-9_-]{0,63}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/,
);
export const cursorPattern = /^[A-Za-z0-9_-]{1,128}$/;
const decisionReference = patterned(/^C[0-9]{2}$/);

export function isRecord(value: unknown): value is JsonRecord {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function patterned(pattern: RegExp): Validator {
  return (value) => matches(value, pattern);
}

function text(max: number, min = 0): Validator {
  return (value) => {
    if (typeof value !== "string") return false;
    const length = [...value].length;
    return min <= length && length <= max;
  };
}

function integer(min: number, max = Number.MAX_SAFE_INTEGER): Validator {
  return (value, parent, key) =>
    typeof value === "number" &&
    Number.isSafeInteger(value) &&
    min <= value &&
    value <= max &&
    !(parent !== undefined && key !== undefined && wireFloat(parent, key));
}

function choices(...allowed: (string | boolean)[]): Validator {
  return (value) => allowed.some((choice) => choice === value);
}

function nullable(validate: Validator): Validator {
  return (value, parent, key) => value === null || validate(value, parent, key);
}

function array(validate: Validator, max: number, min = 0): Validator {
  return (value) =>
    Array.isArray(value) &&
    min <= value.length &&
    value.length <= max &&
    value.every((item, index) => validate(item, value, String(index)));
}

function exact(shape: Record<string, Validator>): Validator {
  const fields = Object.keys(shape);
  return (value) =>
    isRecord(value) &&
    Object.keys(value).length === fields.length &&
    fields.every(
      (key) => Object.hasOwn(value, key) && shape[key](value[key], value, key),
    );
}

const boolean: Validator = (value) => typeof value === "boolean";
const generation = integer(1);
const label = text(64, 1);
const sourceText = text(2000);
const recommendation = choices("continue", "return");
const sourceDate: Validator = (value) =>
  typeof value === "string" && isWireTimestamp(value + "T00:00:00Z");
const synthetic = choices(true);
const downstreamShape = {
  sequence: generation,
  revision: generation,
  generation,
  status: choices(
    "submitted",
    "rejected",
    "correction_requested",
    "corrected",
    "approved",
    "posting_pending",
    "posting_succeeded",
    "posting_failed",
    "posting_unknown",
  ),
  source_time: isWireTimestamp,
  received_at: isWireTimestamp,
  current: boolean,
};

export const downstreamSnapshot = exact(downstreamShape);
export const downstreamPage = exact({
  events: array(
    exact({
      ...downstreamShape,
      event_id: patterned(/^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/),
    }),
    100,
  ),
  next_cursor: nullable(patterned(cursorPattern)),
  snapshot: nullable(downstreamSnapshot),
});

const assignment = exact({
  assignee: subject,
  assigned_by: subject,
  assigned_at: isWireTimestamp,
});

const caseRun = exact({
  run_id: runId,
  release_id: releaseId,
  generation,
  status: runStatus,
  created_at: isWireTimestamp,
  finished_at: nullable(isWireTimestamp),
  review_id: nullable(reviewId),
});

const disposition = exact({
  run_id: runId,
  generation,
  review_id: reviewId,
  decision_id: decisionId,
  packet_digest: digest,
  result_digest: digest,
  recommendation,
  published_at: isWireTimestamp,
  current: boolean,
});

const caseHistory = exact({
  generation,
  revision: generation,
  source_as_of: isWireTimestamp,
  changed_at: isWireTimestamp,
  reason: text(240, 1),
  run: nullable(caseRun),
  disposition: nullable(disposition),
});

const caseIdentity = {
  acr_id: patterned(acrIdPattern),
  revision: generation,
  division: label,
  agreement_id: agreementId,
  source_as_of: isWireTimestamp,
};

const caseSummary = {
  ...caseIdentity,
  generation,
  source_fresh: boolean,
  updated_at: isWireTimestamp,
  age_seconds: integer(0),
  current_run: nullable(caseRun),
  current_disposition: nullable(disposition),
  assignment: nullable(assignment),
  downstream: nullable(downstreamSnapshot),
};

export const caseList = exact({ cases: array(exact(caseSummary), 100) });

const amount = nullable(patterned(/^-?(0|[1-9][0-9]{0,17})\.[0-9]{1,6}$/));
const change = exact({
  id: sourceText,
  kind: sourceText,
  current: amount,
  requested: amount,
  pc1: amount,
  preferred: amount,
  currency: sourceText,
  unit: sourceText,
  document_id: sourceText,
});

const sourceDossier = exact({
  ...caseIdentity,
  effective_on: sourceDate,
  opa_status: sourceText,
  policy_id: sourceText,
  documents: array(exact({ id: sourceText, text: sourceText }), 4),
  changes: array(change, 8),
  coverage_complete: boolean,
});

const caseSnapshotShape = exact({
  ...caseSummary,
  dossier: sourceDossier,
  history: array(caseHistory, 50),
  history_truncated: boolean,
  assignment_history: array(assignment, 50),
  assignment_history_truncated: boolean,
  policy_disclaimer: sourceText,
  sla: choices("not_configured"),
  risk: choices("not_configured"),
});

export const caseSnapshot: Validator = (value) => {
  if (!caseSnapshotShape(value) || !isRecord(value) || !isRecord(value.dossier))
    return false;
  const dossier = value.dossier;
  return (
    canonicalJson(dossier).length <= 16000 &&
    Object.keys(caseIdentity).every((key) => value[key] === dossier[key])
  );
};

const fixtureRole = exact({
  subject,
  role: choices(
    "specialist",
    "independent_coe",
    "controls_observer",
    "supervisor",
  ),
  divisions: array(label, 8),
  approval_levels: array(label, 8),
});

const demoPolicy = exact({
  id: label,
  synthetic,
  disclaimer: sourceText,
  division: label,
  currency: label,
  unit: label,
  freshness_max_age_seconds: integer(1, 86400),
  delta_scale: integer(0, 6),
  rounding: label,
  approval_level: label,
  route_role: label,
  return_role: label,
  price_rule_id: label,
  reference_comparison: label,
  opa_rule_id: label,
  opa_held_kind: label,
  change_kinds: array(label, 8, 1),
  opa_statuses: array(label, 8, 1),
  owner_decisions: array(decisionReference, 12),
});

export const policyView = exact({
  policy: demoPolicy,
  digest,
  disclaimer: sourceText,
  unresolved_decisions: array(decisionReference, 12),
  roles: array(fixtureRole, 8),
});

const claimFields: Validator = (value) => {
  if (!isRecord(value)) return false;
  const count = Object.keys(value).length;
  return 1 <= count && count <= 12 && canonicalJson(value).length <= 16000;
};

export const claim = exact({
  claim_id: patterned(/^clm_[a-f0-9]{24}$/),
  acr_id: patterned(acrIdPattern),
  generation,
  run_id: runId,
  release_id: releaseId,
  review_id: reviewId,
  decision_id: decisionId,
  packet_digest: digest,
  result_digest: digest,
  recommendation,
  fields: claimFields,
  claimed_at: isWireTimestamp,
  current: boolean,
  synthetic,
});
