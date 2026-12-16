import { canonicalJson, sha256 } from "./canonical.js";
import {
  digestPattern,
  evaluatorPattern,
  logicPin,
  validateFrozenLogic,
  validateLogicCases,
  validateLogicDefinition,
} from "./logic-contract.js";
import { releaseIdPattern } from "./dependency-contract.js";
import { runStatus } from "./wire.js";
import {
  array,
  boundedText,
  integer,
  matches,
  namePattern,
  object,
  requireValid,
  safeLogicField,
} from "./schema-wire.js";
import type { Data } from "./schema-wire.js";
import type {
  LogicDraft,
  LogicFrozen,
  LogicSaveRequest,
  LogicSummary,
  LogicTestRequest,
  LogicTestResult,
  LogicUsage,
} from "./types.js";

const maximum = Number.MAX_SAFE_INTEGER;

export function logicRevision(data: Data, min = 1): boolean {
  return integer(data, "revision", data.revision, min, maximum);
}

export function validateSaveRequest(value: unknown): LogicSaveRequest {
  const data = object(
    value,
    "revision visibility workflow_id definition case_reasons",
  );
  requireValid(logicRevision(data, 0));
  requireValid(
    (data.visibility === "private" && matches(data.workflow_id, namePattern)) ||
      (data.visibility === "shared" && data.workflow_id === null),
  );
  validateLogicDefinition(data.definition);
  const reasons = Object.entries(object(data.case_reasons));
  requireValid(
    reasons.length <= 100 &&
      reasons.every(
        ([key, reason]) =>
          matches(key, namePattern) &&
          typeof reason === "string" &&
          boundedText(reason.trim(), 1000, 1),
      ),
  );
  return value as LogicSaveRequest;
}

export async function logicDraft(
  value: unknown,
  id?: string,
): Promise<LogicDraft> {
  const data = object(
    value,
    "revision visibility workflow_id definition case_reasons id digest",
  );
  const { id: actualId, digest, ...request } = data;
  requireValid(
    logicRevision(data) &&
      matches(actualId, namePattern) &&
      (id === undefined || id === actualId) &&
      matches(digest, digestPattern),
  );
  const validated = validateSaveRequest(request);
  requireValid(
    validated.definition.id === actualId &&
      (await sha256(validated.definition)) === digest,
  );
  return value as LogicDraft;
}

export async function logicSummaries(value: unknown): Promise<LogicSummary[]> {
  requireValid(Array.isArray(value));
  const ids = new Set<string>();
  for (const item of value) {
    const data = object(item);
    if (Object.hasOwn(data, "definition")) await logicDraft(data);
    else {
      object(data, "id visibility workflow_id digest version label");
      requireValid(
        data.visibility === "shared" &&
          data.workflow_id === null &&
          matches(data.digest, digestPattern) &&
          boundedText(data.label, 60, 1) &&
          integer(data, "version", data.version, 1, maximum),
      );
    }
    requireValid(matches(data.id, namePattern) && !ids.has(data.id));
    ids.add(data.id);
  }
  return value as LogicSummary[];
}

export async function logicVersion(
  value: unknown,
  id: string,
  version?: number,
  digest?: string,
): Promise<LogicFrozen> {
  const frozen = await validateFrozenLogic(value);
  requireValid(
    frozen.id === id &&
      (version === undefined || frozen.version === version) &&
      (digest === undefined || frozen.digest === digest),
  );
  return frozen;
}

export async function logicVersions(
  value: unknown,
  id: string,
): Promise<LogicFrozen[]> {
  requireValid(Array.isArray(value));
  const items = await Promise.all(value.map((item) => logicVersion(item, id)));
  requireValid(
    new Set(items.map((item) => item.version)).size === items.length,
  );
  return items;
}

export function logicUsage(value: unknown): LogicUsage[] {
  requireValid(Array.isArray(value));
  for (const item of value) {
    const data = object(
      item,
      "workflow_id node_id version digest",
      "revision release_id",
    );
    requireValid(
      matches(data.workflow_id, namePattern) &&
        matches(data.node_id, namePattern) &&
        integer(data, "version", data.version, 1, maximum) &&
        matches(data.digest, digestPattern),
    );
    requireValid(
      Object.hasOwn(data, "release_id")
        ? !Object.hasOwn(data, "revision") &&
            matches(data.release_id, releaseIdPattern)
        : logicRevision(data),
    );
  }
  return value as LogicUsage[];
}

export function logicRevisionRequest(
  value: unknown,
  mode: "test" | "publish",
): Data {
  const data = object(
    value,
    "revision digest",
    mode === "test" ? "cases" : "acknowledgement",
  );
  requireValid(logicRevision(data) && matches(data.digest, digestPattern));
  if (Object.hasOwn(data, "cases")) validateLogicCases(data.cases);
  if (Object.hasOwn(data, "acknowledgement"))
    acknowledgement(data.acknowledgement, data.digest);
  return data;
}

export function acknowledgement(value: unknown, digest: unknown): void {
  const data = object(value, "digest analyzer");
  requireValid(
    matches(data.digest, digestPattern) &&
      data.digest === digest &&
      data.analyzer === "unique/1",
  );
}

export function logicExplanation(value: unknown): void {
  const data = object(value, "entries selected_row truncated");
  requireValid(
    (data.selected_row === null || matches(data.selected_row, namePattern)) &&
      typeof data.truncated === "boolean",
  );
  const entries = array(data.entries, 200);
  requireValid(canonicalJson(value).length <= 64 * 1024);
  entries.forEach((entry) => {
    requireValid(matches(object(entry).clause_id, namePattern));
  });
}

function errorFields(value: Data): void {
  requireValid(matches(value.code, namePattern));
  if (Object.hasOwn(value, "field")) requireValid(safeLogicField(value.field));
  if (Object.hasOwn(value, "clause_id"))
    requireValid(matches(value.clause_id, namePattern));
}

export function logicReceipt(value: unknown, payload: unknown): void {
  const data = object(value, "pin evaluator explanation", "error");
  logicPin(data.pin);
  requireValid(matches(data.evaluator, evaluatorPattern));
  logicExplanation(data.explanation);
  if (Object.hasOwn(data, "error")) {
    const error = object(data.error, "kind code", "field clause_id");
    requireValid(
      (error.kind === "evaluation_error" || error.kind === "input_error") &&
        Object.keys(object(payload)).length === 0,
    );
    errorFields(error);
  }
}

export function logicTestResult(
  value: unknown,
  request: LogicTestRequest,
): LogicTestResult {
  const data = object(
    value,
    "revision digest evaluator passed cases coverage analysis",
  );
  requireValid(
    logicRevision(data) &&
      data.revision === request.revision &&
      data.digest === request.digest &&
      typeof data.passed === "boolean" &&
      matches(data.evaluator, evaluatorPattern),
  );
  const cases = array(data.cases, 100);
  const ids = new Set<string>();
  requireValid(
    request.cases === undefined || request.cases.length === cases.length,
  );
  for (const [index, item] of cases.entries()) {
    const entry = object(item, "id passed expect actual");
    requireValid(
      matches(entry.id, namePattern) &&
        !ids.has(entry.id) &&
        typeof entry.passed === "boolean",
    );
    ids.add(entry.id);
    validateLogicCases([{ id: entry.id, inputs: {}, expect: entry.expect }]);
    if (request.cases) {
      const expected = request.cases[index];
      requireValid(
        entry.id === expected.id &&
          canonicalJson(entry.expect) === canonicalJson(expected.expect),
      );
    }
    const actual = object(entry.actual);
    if (actual.kind === "output") {
      object(actual, "kind outputs explanation budget");
      requireValid(canonicalJson(object(actual.outputs)).length <= 16000);
    } else {
      object(actual, "kind code explanation budget", "field clause_id");
      requireValid(
        actual.kind === "evaluation_error" || actual.kind === "input_error",
      );
      errorFields(actual);
    }
    logicExplanation(actual.explanation);
    const budget = object(actual.budget, "operations");
    requireValid(integer(budget, "operations", budget.operations, 0, 10000));
    requireValid(!data.passed || entry.passed);
  }
  const coverage = object(data.coverage, "rows otherwise");
  const rows = array(coverage.rows, 50);
  requireValid(
    rows.every((row) => matches(row, namePattern)) &&
      new Set(rows).size === rows.length &&
      typeof coverage.otherwise === "boolean",
  );
  const analysis = object(
    data.analysis,
    "status analyzer issues otherwise_reachable",
  );
  requireValid(
    analysis.analyzer === "unique/1" &&
      (analysis.status === "proven" ||
        analysis.status === "defect" ||
        analysis.status === "inconclusive") &&
      (analysis.otherwise_reachable === null ||
        typeof analysis.otherwise_reachable === "boolean"),
  );
  for (const item of array(analysis.issues, 512)) {
    const issue = object(item, "code message", "field clause_id");
    requireValid(typeof issue.message === "string");
    errorFields(issue);
  }
  return value as LogicTestResult;
}
