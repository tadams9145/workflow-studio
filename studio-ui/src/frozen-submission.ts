import { useEffect, useState } from "react";
import {
  canonicalJson,
  sha256,
} from "../../packages/workflow-studio-client/src/canonical";
import { deepFreeze } from "../../packages/workflow-studio-client/src/certified-types";
import { isWireTimestamp } from "../../packages/workflow-studio-client/src/wire";
import { pricingWorkflowId } from "./common/pricing-workflow";
import { decodeDraft } from "./common/workflow-json";
import type { ReleaseEvidence, ReleaseGovernance } from "./PricingRelease";
import type { CaseRun, PricingCase } from "./PricingCases";
import type { History } from "./compare-active";
import { typeEvidencePath, type TypeCaseRun } from "./type-cases";
import { readRefused } from "./type-refusals";
import type { Release } from "./types";
import type { TypeCase } from "./workflow-types";

export type ReleaseTarget = Pick<
  Release,
  "id" | "workflow_id" | "version" | "digest"
>;
type FrozenRun = (TypeCaseRun | CaseRun) & {
  spec_digest: string;
  operations_digest: string;
  cases_digest: string;
};
export type Submission = ReleaseEvidence<FrozenRun, TypeCase | PricingCase>;
export type EvidenceRead =
  Submission | "failed" | "refused" | "mismatch" | "absent" | null;
type ReadApi = <T>(
  path: string,
  method?: string,
  body?: unknown,
  decode?: (text: string) => Promise<T>,
) => Promise<T>;

const text = (value: unknown): value is string =>
  typeof value === "string" && !!value.trim();
const strings = (value: unknown) =>
  Array.isArray(value) && value.every((item) => typeof item === "string");
const digest = (value: unknown) => text(value) && /^[a-f0-9]{64}$/.test(value);
const record = (value: unknown) =>
  !!value && typeof value === "object" && !Array.isArray(value);

function validTarget(target: ReleaseTarget) {
  return (
    /^rel_[a-f0-9]{24}$/.test(target.id) &&
    text(target.workflow_id) &&
    Number.isSafeInteger(target.version) &&
    target.version > 0 &&
    digest(target.digest)
  );
}

export function matchesGovernance(
  target: ReleaseTarget,
  value: ReleaseGovernance | null,
): value is ReleaseGovernance {
  return (
    !!value &&
    validTarget(target) &&
    value.release_id === target.id &&
    value.workflow_id === target.workflow_id &&
    value.version === target.version &&
    value.release_digest === target.digest &&
    ["required", "untyped-development", "untyped-production"].includes(
      value.submission_policy,
    ) &&
    typeof value.activatable === "boolean" &&
    (value.current === null ||
      (!!value.current &&
        validTarget(value.current) &&
        value.current.status === "active" &&
        value.current.workflow_id === target.workflow_id &&
        (value.current.id === target.id
          ? value.current.version === target.version &&
            value.current.digest === target.digest &&
            value.status === "active"
          : value.current.version !== target.version))) &&
    text(value.publisher) &&
    Array.isArray(value.authors) &&
    value.authors.length > 0 &&
    value.authors.every(text) &&
    isWireTimestamp(value.published_at) &&
    text(value.status) &&
    (value.changed_by == null || text(value.changed_by)) &&
    (value.changed_at == null || isWireTimestamp(value.changed_at))
  );
}

/** An acknowledgement can be lost after commit. Always reread the selected
 * version, even when it is outside the first page of the workflow list. */
export async function changeAndRead(
  api: ReadApi,
  target: ReleaseTarget,
  change: "activate" | "quarantine" | "restore",
) {
  const base = `/releases/${encodeURIComponent(target.id)}`;
  const expected = {
    activate: "active",
    quarantine: "quarantined",
    restore: "published",
  };
  let answer: ReleaseGovernance | null = null;
  let failure: unknown = null;
  try {
    const reply = await api<ReleaseGovernance>(
      `${base}/${change}?versioned=true`,
      "POST",
    );
    if (!matchesGovernance(target, reply) || reply.status !== expected[change])
      throw new Error("The response does not confirm this version’s status.");
    answer = reply;
  } catch (error) {
    failure = error;
  }
  let latest: ReleaseGovernance | null = null;
  try {
    const current = await api<ReleaseGovernance>(`${base}/governance`);
    if (matchesGovernance(target, current)) latest = current;
  } catch {
    // The caller keeps controls unavailable when the outcome is uncertain.
  }
  return { answer, latest, failure };
}

const verified = new WeakSet<Submission>();

export function matchesSubmission(
  target: ReleaseTarget,
  evidence: EvidenceRead,
): evidence is Submission {
  return (
    !!evidence &&
    typeof evidence === "object" &&
    verified.has(evidence) &&
    evidence.release_id === target.id &&
    evidence.release_digest === target.digest &&
    evidence.workflow_id === target.workflow_id &&
    evidence.version === target.version
  );
}

function passed(
  cases: Submission["cases"],
  results: FrozenRun["results"],
  legacy: boolean,
) {
  if (
    !Array.isArray(cases) ||
    cases.length < 3 ||
    cases.length > 12 ||
    !Array.isArray(results) ||
    cases.length !== results.length ||
    new Set(cases.map((item) => item.name)).size !== cases.length ||
    !cases.some((item) => item.action === "approve") ||
    !cases.some((item) => item.action === "reject")
  )
    return false;
  return cases.every((item, index) => {
    const row = results[index];
    if (
      !text(item.name) ||
      item.name !== row.name ||
      row.passed !== true ||
      !Array.isArray(row.failures) ||
      row.failures.length !== 0 ||
      !["approve", "reject"].includes(item.action) ||
      item.action !== row.action ||
      item.expected_outcome !==
        (item.action === "approve" ? "approved" : "returned") ||
      item.expected_outcome !== row.expected_outcome ||
      row.actual_outcome !== row.expected_outcome ||
      row.status !== (item.action === "approve" ? "completed" : "rejected")
    )
      return false;
    if (legacy)
      return (
        "expected_route" in item &&
        "actual_route" in row &&
        ["route", "return"].includes(item.expected_route) &&
        item.expected_route === row.expected_route &&
        row.actual_route === row.expected_route
      );
    return (
      "expected" in item &&
      "observed" in row &&
      record(item.expected) &&
      record(row.expected) &&
      record(row.observed) &&
      canonicalJson(item.expected) === canonicalJson(row.expected) &&
      Object.values(row.observed).every(
        (value) => value === null || typeof value === "string",
      ) &&
      Object.entries(row.expected).every(
        ([key, value]) =>
          typeof value === "string" &&
          Object.hasOwn(row.observed, key) &&
          row.observed[key] === value,
      )
    );
  });
}

/** Verify the stored payload itself. The draft, currently installed type, and
 * subsequent activation totals say nothing about what was confirmed here. */
export async function checkedEvidence(
  target: ReleaseTarget,
  value: unknown,
): Promise<Submission | null> {
  try {
    const evidence = deepFreeze(value as Submission);
    const { run, summary, confirmation, cases, revision } = evidence;
    if (
      !validTarget(target) ||
      evidence.release_id !== target.id ||
      evidence.release_digest !== target.digest ||
      evidence.workflow_id !== target.workflow_id ||
      evidence.version !== target.version ||
      (evidence.export_blocker !== undefined && !text(evidence.export_blocker)) ||
      !Number.isSafeInteger(revision) ||
      revision < 1 ||
      revision !== run.revision ||
      revision !== confirmation.revision ||
      !text(confirmation.confirmed_by) ||
      !text(run.ran_by) ||
      !isWireTimestamp(run.ran_at) ||
      !isWireTimestamp(confirmation.confirmed_at) ||
      !isWireTimestamp(evidence.recorded_at) ||
      run.mode !== "synthetic/offline" ||
      !digest(run.spec_digest) ||
      !digest(run.operations_digest) ||
      confirmation.results_digest !== run.results_digest ||
      confirmation.summary_digest !== summary.digest ||
      !text(summary.name) ||
      typeof summary.description !== "string" ||
      ![
        summary.reads,
        summary.ai_drafts,
        summary.rules,
        summary.decides,
        summary.saves,
        summary.access,
        summary.connections,
      ].every(strings) ||
      !Array.isArray(summary.blocks) ||
      !summary.blocks.length ||
      !summary.blocks.every(
        (block) =>
          text(block.label) && text(block.kind) && strings(block.settings),
      ) ||
      !strings(evidence.access) ||
      canonicalJson(evidence.access) !== canonicalJson(summary.access) ||
      !passed(cases, run.results, target.workflow_id === pricingWorkflowId)
    )
      return null;
    const { digest: summaryDigest, ...body } = summary;
    const { spec_digest, operations_digest, cases_digest, results } = run;
    const [caseHash, summaryHash, resultHash] = await Promise.all([
      sha256(cases),
      sha256(body),
      sha256({
        revision,
        spec_digest,
        operations_digest,
        cases_digest,
        results,
      }),
    ]);
    if (
      caseHash !== cases_digest ||
      summaryHash !== summaryDigest ||
      resultHash !== run.results_digest
    )
      return null;
    verified.add(evidence);
    return evidence;
  } catch {
    return null;
  }
}

/** The evidence endpoint uses this same refusal for some typed versions.
 * Only the independent governance read can establish a development exception. */
export function evidenceFailure(failure: unknown, legacy: boolean) {
  if (
    !legacy &&
    failure &&
    typeof failure === "object" &&
    "statusCode" in failure &&
    failure.statusCode === 404 &&
    "code" in failure &&
    failure.code === "type_evidence_unavailable"
  )
    return "absent";
  return !legacy && readRefused(failure) ? "refused" : "failed";
}

/** The original submission, each replay and historical totals are separate
 * records. Verify the page on its own before rendering any per-case details. */
export async function checkedReplays(
  history: History,
  target: ReleaseTarget,
  evidence: EvidenceRead,
  before?: number,
  latest?: NonNullable<History["legacy_totals"]>,
): Promise<History> {
  const invalid = new Error(
    "The activation records do not match this submission.",
  );
  const matches = (item: Pick<History, "release_id" | "release_digest">) =>
    item.release_id === target.id && item.release_digest === target.digest;
  const validTotals = (item: NonNullable<History["legacy_totals"]>) =>
    matches(item) &&
    Number.isSafeInteger(item.total) &&
    item.total > 0 &&
    Number.isSafeInteger(item.passed) &&
    item.passed >= 0 &&
    item.passed <= item.total &&
    text(item.ran_by) &&
    isWireTimestamp(item.ran_at) &&
    typeof item.rerun === "boolean";
  if (
    !matchesSubmission(target, evidence) ||
    !matches(history) ||
    (history.legacy_totals !== null && !validTotals(history.legacy_totals)) ||
    !Array.isArray(history.receipts) ||
    history.receipts.length > 10
  )
    throw invalid;
  if (latest && before === undefined) {
    const newest = history.receipts[0] ?? history.legacy_totals;
    if (
      !newest ||
      !validTotals(latest) ||
      latest.total !== newest.total ||
      latest.passed !== newest.passed ||
      latest.ran_by !== newest.ran_by ||
      latest.ran_at !== newest.ran_at ||
      latest.rerun !== newest.rerun
    )
      throw invalid;
  }
  let prior = before;
  for (const row of history.receipts) {
    if (
      !validTotals(row) ||
      !row.rerun ||
      row.passed !== row.total ||
      !Number.isSafeInteger(row.sequence) ||
      row.sequence < 1 ||
      (prior !== undefined && row.sequence !== prior - 1) ||
      row.submission_digest !== evidence.run.results_digest ||
      !("cases_digest" in row) ||
      row.cases_digest !== evidence.run.cases_digest ||
      !Array.isArray(row.results) ||
      row.results.length !== row.total ||
      !passed(
        evidence.cases,
        row.results as unknown as FrozenRun["results"],
        target.workflow_id === pricingWorkflowId,
      ) ||
      !row.results.every(
        (result) =>
          Array.isArray(result.steps) &&
          result.steps.every((step) => text(step.node_id) && text(step.status)),
      ) ||
      !("results_digest" in row) ||
      row.results_digest !== (await sha256(row.results))
    )
      throw invalid;
    prior = row.sequence;
  }
  if (history.next_before !== (prior && prior > 1 ? prior : null))
    throw invalid;
  return history;
}

export function useFrozenEvidence(
  api: ReadApi,
  target: ReleaseTarget,
  enabled = true,
): EvidenceRead {
  const { id, version, workflow_id, digest } = target;
  const key = JSON.stringify([id, version, workflow_id, digest]);
  const [read, setRead] = useState<{ key: string; value: EvidenceRead }>();
  useEffect(() => {
    let current = true;
    setRead(undefined);
    if (!enabled) return;
    const legacy = workflow_id === pricingWorkflowId;
    const path = legacy
      ? `/releases/${encodeURIComponent(id)}/pricing-cases`
      : typeEvidencePath(id);
    api(path, "GET", undefined, decodeDraft)
      .then((value) =>
        checkedEvidence({ id, version, workflow_id, digest }, value),
      )
      .then(
        (value) => current && setRead({ key, value: value ?? "mismatch" }),
        (failure) =>
          current &&
          setRead({
            key,
            value: evidenceFailure(failure, legacy),
          }),
      );
    return () => {
      current = false;
    };
  }, [api, enabled, key, id, version, workflow_id, digest]);
  return enabled && read?.key === key ? read.value : null;
}
