import { canonicalJson } from "../../packages/workflow-studio-client/src/canonical";

const NORMAL_DEADLINE = 15_000;
const CASE_RUN_DEADLINE = 60_000;

function comparesCases(path: string, method: string): boolean {
  return method === "POST" && /^\/workflows\/[^/]+\/cases\/compare$/.test(path);
}

export function requestTimeoutMessage(path: string, method: string): string {
  return comparesCases(path, method)
    ? "The comparison timed out. Choose Compare with active to run the examples again."
    : "The response timed out. Check run history before retrying. A run may already have finished.";
}

export function requestDeadline(path: string, method: string): number {
  // Active and draft examples each get a full case run, one set after the other.
  if (comparesCases(path, method)) return 2 * CASE_RUN_DEADLINE;
  return method === "POST" &&
    /^\/workflows\/[^/]+\/(?:pricing-)?cases\/test$/.test(path)
    ? CASE_RUN_DEADLINE
    : NORMAL_DEADLINE;
}

export const CASES_STILL_RUNNING =
  "Still running cases. Studio will show the results when it answers.";
export const CASE_RUN_UNKNOWN =
  "Studio has not confirmed the case run. Check saved results before confirming or submitting.";

export async function observeCaseRun<T>(
  work: Promise<T>,
  onSlow: () => void,
  delay = NORMAL_DEADLINE,
): Promise<T> {
  const timer = setTimeout(onSlow, delay);
  try {
    return await work;
  } finally {
    clearTimeout(timer);
  }
}

export function caseRunUnknown(error: unknown): boolean {
  const outcome = (error as { outcome?: unknown } | null)?.outcome;
  return outcome !== "rejected" && outcome !== "not_sent";
}

type SavedRun = { ran_at: string; results_digest: string } | null;

export function savedCaseRun(run: SavedRun): string | undefined {
  return run ? `${run.ran_at}/${run.results_digest}` : undefined;
}

export function matchesNewCaseRun(
  before: string | undefined,
  run: SavedRun,
  submitted: unknown,
  saved: unknown,
): boolean {
  return (
    !!run &&
    savedCaseRun(run) !== before &&
    canonicalJson(submitted) === canonicalJson(saved)
  );
}
