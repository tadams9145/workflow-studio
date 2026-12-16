import type {
  CaseAction,
  CaseOutcome,
  TypeCase,
  TypesApi,
} from "./workflow-types";
import type { ActivationCases } from "./release-lifecycle";

type Values = Record<string, unknown>;
type Expectation = Pick<TypeCase, "expected" | "action" | "expected_outcome">;
type Step = { node_id: string; status: string };
export interface Rehearsal {
  steps: Step[];
  observed: Record<string, string | null>;
  outcome: CaseOutcome | null;
  blocked: string | null;
  source_digest: string | null;
  approval_level: string | null;
  business: Values | null;
  metadata: Values;
  origins: Record<string, string>;
  findings: {
    id: string;
    rule_version: string;
    class: string;
    label: string;
    route: string;
    lines: string[];
  }[];
  passed_submitted: boolean | null;
  passed_draft: boolean | null;
}
export interface ComparedCase {
  name: string;
  membership:
    "added" | "missing" | "matched" | "action_changed" | "input_changed";
  comparable: boolean;
  reason: string | null;
  action: CaseAction | null;
  facts: Record<string, Values>;
  submitted_expectation: Expectation | null;
  draft_expectation: Expectation | null;
  expectation_changed: boolean;
  active: Rehearsal | null;
  draft: Rehearsal | null;
  changes: string[];
  metadata_changes: string[];
  first_difference: string | null;
}
export interface Definition {
  type_id: string;
  type_version: number;
  reviewers: Record<string, Values>;
  origins: Record<string, string>;
  schema: Record<string, Record<string, Values>>;
  rules: Record<
    string,
    { left: string; operator: string; right: string; route: string }
  >;
  caller_issues: string[];
}
export interface Comparison {
  mode: "synthetic/offline";
  workflow_id: string;
  revision: number;
  active_release_id: string;
  active_version: number;
  active_digest: string;
  draft_digest: string;
  active: Definition;
  draft: Definition;
  reviewer_changed: boolean;
  schema_changed: boolean;
  origins_changed: boolean;
  compatibility: {
    status: "compatible" | "breaking" | "review_required";
    changes: {
      code: string;
      path: string;
      remediation: string;
      kind: string;
    }[];
  };
  cases: ComparedCase[];
}

export interface Selection {
  revision: number;
  cases: readonly (Omit<TypeCase, "inputs"> & {
    inputs?: Record<string, unknown> | null;
  })[];
}
export async function readComparison(
  api: TypesApi,
  workflowId: string,
  body: Selection,
) {
  const answer = await api<Comparison>(
    `/workflows/${encodeURIComponent(workflowId)}/cases/compare`,
    "POST",
    body,
  );
  const selected = answer.cases.filter((row) => row.membership !== "missing");
  if (
    answer.workflow_id !== workflowId ||
    answer.revision !== body.revision ||
    answer.mode !== "synthetic/offline" ||
    !answer.active_release_id ||
    selected.length !== body.cases.length ||
    selected.some((row, i) => {
      const original = body.cases[i];
      const draft = row.draft_expectation;
      return (
        row.name !== original.name ||
        row.action !== original.action ||
        !draft ||
        draft.action !== original.action ||
        draft.expected_outcome !== original.expected_outcome ||
        Object.keys(draft.expected).length !==
          Object.keys(original.expected).length ||
        Object.entries(original.expected).some(
          ([key, value]) => draft.expected[key] !== value,
        )
      );
    })
  ) {
    throw new Error(
      "The comparison belongs to a different draft or case selection. Compare again.",
    );
  }
  return answer;
}

type Total = ActivationCases & { release_id: string; release_digest: string };
export interface History {
  release_id: string;
  release_digest: string;
  legacy_totals: Total | null;
  receipts: (Total & {
    sequence: number;
    submission_digest: string;
    results: {
      name: string;
      actual_outcome: string;
      expected_outcome: string;
      observed?: Values;
      expected?: Values;
      actual_route?: string;
      expected_route?: string;
      steps: Step[];
    }[];
  })[];
  next_before: number | null;
}

export async function readReplays(
  api: TypesApi,
  id: string,
  digest: string,
  before?: number,
) {
  const page = await api<History>(
    `/releases/${encodeURIComponent(id)}/activation-replays${before ? `?before=${before}` : ""}`,
  );
  const matches = (entry: { release_id: string; release_digest: string }) =>
    entry.release_id === id && entry.release_digest === digest;
  if (
    !matches(page) ||
    (page.legacy_totals && !matches(page.legacy_totals)) ||
    page.receipts.some(
      (row) => !matches(row) || row.results.length !== row.total,
    )
  ) {
    throw new Error("The activation records do not match this release.");
  }
  return page;
}
