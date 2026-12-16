import type { PricingSummary } from "./PricingCases";
import { formInputValue } from "./type-request";
import type {
  CaseAction,
  CaseOutcome,
  FormField,
  ObservedField,
  TypeCase,
  TypesApi,
} from "./workflow-types";

/**
 * The example cases of a draft of a certified type, as the case routes give and take them.
 * The server runs the cases and judges each one; this module only reads its answer.
 */

export interface TypeCaseResult {
  name: string;
  passed: boolean;
  action: CaseAction;
  expected_outcome: CaseOutcome;
  actual_outcome: CaseOutcome | null;
  status: string;
  failures: string[];
  expected: Record<string, string>;
  observed: Record<string, string | null>;
}
export interface TypeCaseRun {
  mode: string;
  revision: number;
  results: TypeCaseResult[];
  results_digest: string;
  ran_by: string;
  ran_at: string;
}
export interface TypeConfirmation {
  revision: number;
  results_digest: string;
  summary_digest: string;
  confirmed_by: string;
  confirmed_at: string;
}
export interface TypeCaseState {
  workflow_id: string;
  revision: number;
  cases: TypeCase[];
  edited_by: string | null;
  edited_at: string | null;
  run: TypeCaseRun | null;
  confirmation: TypeConfirmation | null;
  summary: PricingSummary;
  can_confirm: boolean;
  ready: boolean;
  blockers: string[];
}

export const MIN_CASES = 3;
export const MAX_CASES = 12;
const NAME = /^[a-z][a-z0-9_.-]{0,63}$/;

export type CasePart = "name" | "form" | "action" | "expected_outcome" | "expected";

/** A case keeps form values, or a complete request that this screen does not edit. */
export function caseMode(item: TypeCase): "form" | "request" {
  return item.form ? "form" : "request";
}

export function editableParts(item: TypeCase): CasePart[] {
  return caseMode(item) === "form"
    ? ["name", "form", "action", "expected_outcome", "expected"]
    : ["name", "action", "expected_outcome", "expected"];
}

/** The value a case gives one form field; one it leaves out takes the form's default. */
export function formValue(item: TypeCase, field: FormField): string {
  return item.form?.[field.name] ?? field.default;
}

export function setFormValue(
  item: TypeCase,
  field: FormField,
  value: string,
): TypeCase {
  if (!item.form) return item;
  return { ...item, form: { ...item.form, [field.name]: value } };
}

/** States what one observed value should be, or, given nothing, states no expectation. */
export function setExpected(
  item: TypeCase,
  name: string,
  value: string,
): TypeCase {
  const expected = { ...item.expected };
  if (value) expected[name] = value;
  else delete expected[name];
  return { ...item, expected };
}

export function newCase(form: readonly FormField[], cases: readonly TypeCase[]): TypeCase {
  const names = new Set(cases.map((item) => item.name));
  let number = cases.length + 1;
  while (names.has(`case-${number}`)) number += 1;
  return {
    name: `case-${number}`,
    form: Object.fromEntries(form.map((field) => [field.name, field.default])),
    inputs: null,
    action: "approve",
    expected_outcome: "approved",
    expected: {},
  };
}

/** The problems the screen can name before sending: how many cases, and their names. */
export function caseProblems(cases: readonly TypeCase[]): string[] {
  const problems: string[] = [];
  if (cases.length < MIN_CASES || cases.length > MAX_CASES)
    problems.push(`Write between ${MIN_CASES} and ${MAX_CASES} cases.`);
  const names = new Set<string>();
  cases.forEach((item, index) => {
    const label = item.name || `Case ${index + 1}`;
    if (!NAME.test(item.name))
      problems.push(
        `${label}: use lower-case letters, digits, dots or dashes for the name.`,
      );
    else if (names.has(item.name))
      problems.push(`${label}: give every case its own name.`);
    names.add(item.name);
  });
  return problems;
}

const trimmed = (values: Record<string, string>) =>
  Object.fromEntries(Object.entries(values).map(([key, value]) => [key, value.trim()]));
/** Expectations as sent: trimmed, and one left blank is not sent, so the server can name it. */
const stated = (values: Record<string, string>) =>
  Object.fromEntries(Object.entries(trimmed(values)).filter(([, value]) => value));

/** The body of a rehearsal: each case with only the request it has, its values trimmed. */
export function casesBody(
  revision: number,
  cases: readonly TypeCase[],
  fields: readonly FormField[] = [],
) {
  const kinds = new Map(fields.map((field) => [field.name, field.kind]));
  return {
    revision,
    cases: cases.map(({ name, form, inputs, action, expected_outcome, expected }) =>
      form
        ? {
            name,
            form: Object.fromEntries(Object.entries(form).map(([field, value]) => [
              field, formInputValue(value, kinds.get(field)),
            ])),
            action, expected_outcome, expected: stated(expected),
          }
        : { name, inputs, action, expected_outcome, expected: stated(expected) },
    ),
  };
}

/** What is announced when results arrive. */
export function runAnnouncement(run: { results: { passed: boolean }[] }): string {
  const passed = run.results.filter((result) => result.passed).length;
  return `Cases ran: ${passed} of ${run.results.length} passed.`;
}

export const CONFIRMED_ANNOUNCEMENT = "Summary confirmed.";

export const actionWords: Record<CaseAction, string> = {
  approve: "Approve",
  reject: "Return",
};
export const outcomeWords: Record<CaseOutcome, string> = {
  approved: "Approved",
  returned: "Returned",
};

export interface ResultRow {
  name: string;
  passed: boolean;
  action: string;
  outcome: string;
  expectedOutcome: string;
  values: { label: string; expected: string; observed: string }[];
  failures: string[];
}

/** Each result as the server judged it, with what was expected beside what was observed. */
export function resultRows(
  run: TypeCaseRun,
  observed: readonly ObservedField[],
): ResultRow[] {
  return run.results.map((result) => ({
    name: result.name,
    passed: result.passed,
    action: actionWords[result.action],
    outcome: result.actual_outcome
      ? outcomeWords[result.actual_outcome]
      : `Not decided (${result.status})`,
    expectedOutcome: outcomeWords[result.expected_outcome],
    values: observed.map((field) => ({
      label: field.label,
      expected: result.expected[field.name] ?? "Not stated",
      observed: result.observed[field.name] ?? "None",
    })),
    failures: result.failures,
  }));
}

export interface CaseStateView {
  blockers: string[];
  /** The server's threshold is met and these results have no confirmed summary yet. */
  canConfirm: boolean;
  /** Submit is offered when the server says the draft is ready and no case edit is unrun. */
  canSubmit: boolean;
}

export function caseStateView(
  state: TypeCaseState | null,
  dirty: boolean,
): CaseStateView {
  if (!state) return { blockers: [], canConfirm: false, canSubmit: false };
  if (dirty)
    return {
      blockers: ["Run the changed cases."],
      canConfirm: false,
      canSubmit: false,
    };
  const run = state.run;
  return {
    blockers: state.blockers,
    canConfirm:
      !!run &&
      state.can_confirm &&
      state.confirmation?.results_digest !== run.results_digest,
    // As on the pricing review, only when the server says the draft is ready.
    canSubmit: state.ready,
  };
}

const casesPath = (workflowId: string) =>
  `/workflows/${encodeURIComponent(workflowId)}/cases`;

export function readCases(api: TypesApi, workflowId: string, revision: number) {
  return api<TypeCaseState>(`${casesPath(workflowId)}?revision=${revision}`);
}

export function runCases(
  api: TypesApi,
  workflowId: string,
  revision: number,
  cases: readonly TypeCase[],
  fields?: readonly FormField[],
) {
  return api<TypeCaseState>(
    `${casesPath(workflowId)}/test`,
    "POST",
    casesBody(revision, cases, fields),
  );
}

export function confirmCases(api: TypesApi, workflowId: string, state: TypeCaseState) {
  return api<TypeCaseState>(`${casesPath(workflowId)}/confirm`, "POST", {
    revision: state.revision,
    results_digest: state.run?.results_digest,
    summary_digest: state.summary.digest,
  });
}

/** Where the evidence stored for a submitted version of a typed workflow is read. */
export function typeEvidencePath(releaseId: string): string {
  return `/releases/${encodeURIComponent(releaseId)}/evidence`;
}

/** Who started a submission, and for which workflow. */
export type SubmissionContext = string;

export function submissionContext(
  identity: string,
  workflowId: string | undefined,
): SubmissionContext {
  return `${identity}\n${workflowId ?? ""}`;
}

/** A submission's answer is shown only while the same person has the same workflow open. */
export function submissionBelongs(
  started: SubmissionContext,
  now: SubmissionContext,
): boolean {
  return started === now && !now.endsWith("\n");
}

/** Refusals meaning the server's cases or results changed elsewhere; the panel reads them again. */
export function reloadsCases(code: string | null): boolean {
  return (
    code === "type_results_changed" ||
    code === "type_summary_changed" ||
    code === "type_cases_required"
  );
}

/** The observed fields a case states no value for. Every case must state one for each. */
export function missingExpectations(
  cases: readonly TypeCase[],
  observed: readonly ObservedField[],
): { index: number; name: string }[] {
  return cases.flatMap((item, index) =>
    observed
      .filter((field) => !(item.expected[field.name] ?? "").trim())
      .map((field) => ({ index, name: field.name })),
  );
}

const MISSING = /^Case “(.+)” needs expected values for (.+)\.$/;

/** The case and observed fields the server's refusal of a missing expectation names. */
export function parseMissingExpectations(
  message: string,
): { name: string; fields: string[] } | null {
  const found = MISSING.exec(message.trim());
  if (!found) return null;
  return { name: found[1], fields: found[2].split(", ").map((field) => field.trim()) };
}

/**
 * Where the server's refusal of a missing expectation is shown: beside each field it names,
 * on the case it names, keyed by case position and field. When its words name no case here,
 * it is shown beside every empty expectation. Any other refusal is shown with the panel only.
 */
export function expectationRefusals(
  code: string | null,
  message: string,
  cases: readonly TypeCase[],
  observed: readonly ObservedField[],
): Map<string, string> {
  if (code !== "type_invalid_cases") return new Map();
  const named = parseMissingExpectations(message);
  const index = named ? cases.findIndex((item) => item.name === named.name) : -1;
  if (named && index >= 0) {
    const known = new Set(observed.map((field) => field.name));
    return new Map(
      named.fields
        .filter((field) => known.has(field))
        .map((field) => [`${index}:${field}`, message]),
    );
  }
  return new Map(
    missingExpectations(cases, observed).map(({ index, name }) => [`${index}:${name}`, message]),
  );
}

/**
 * What has happened on one case panel. Every request the panel makes begins with `begin`, and
 * its answer is applied only while the check it returns still holds: any edit, add, discard,
 * or another action or read beginning since then changes the panel, and the answer is not
 * written over what the person now sees.
 */
export class PanelChanges {
  private count = 0;

  /** Something on the panel changed: every answer to an earlier request is now stale. */
  change() {
    this.count += 1;
  }

  /** A request begins: returns whether nothing has changed since. */
  begin(): () => boolean {
    const at = ++this.count;
    return () => at === this.count;
  }
}
