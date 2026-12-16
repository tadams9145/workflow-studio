/**
 * A run opened by someone who may read the run but not its content (06-SPECS.md section 14).
 *
 * The server refuses the full run to anyone but its submitter, a reviewer or an auditor in
 * scope. Every reader in scope may open the run's outline: its steps, their statuses and
 * times, the version, each step's route, and who decided and when, and whether this reader
 * may see the content. A reader without a content role reads the outline first, so no read
 * is refused, and reads the full run only when the outline says it may. The run page shows
 * the outline with the content panels replaced by one line saying who can see them.
 */

export interface OutlineStep {
  sequence: number;
  node_id: string;
  label: string;
  status: "started" | "completed" | "blocked";
  time: string;
  outcome?: string;
  code?: string;
}

export interface OutlineDecision {
  status: "pending" | "approved" | "rejected" | "expired";
  decided_by: string | null;
  decided_at: string | null;
}

export interface RunOutline {
  id: string;
  workflow_name: string;
  release_id: string;
  version: number;
  release_digest: string;
  status: string;
  created_at: string;
  finished_at: string | null;
  reason: { code: string; message: string } | null;
  steps: OutlineStep[];
  decision: OutlineDecision | null;
  content: { visible: boolean; who: string };
}

/** Keys an outline may hold. One that holds anything else is not shown. */
const OUTLINE_KEYS = new Set([
  "id",
  "workflow_name",
  "release_id",
  "version",
  "release_digest",
  "status",
  "created_at",
  "finished_at",
  "reason",
  "steps",
  "decision",
  "content",
]);

/** The outline of this run as the server sent it, or null when it is not one. */
export function outlineFromJson(value: unknown, runId: string): RunOutline | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (Object.keys(record).some((key) => !OUTLINE_KEYS.has(key))) return null;
  const content = record.content as Record<string, unknown> | undefined;
  if (
    record.id !== runId ||
    !Array.isArray(record.steps) ||
    !content ||
    typeof content.visible !== "boolean" ||
    typeof content.who !== "string"
  )
    return null;
  return record as unknown as RunOutline;
}

type Read = <T>(path: string) => Promise<T>;

/** The run when the reader may see its content, otherwise its outline.
 *
 * `contentRole` is true for a person whose role reads every request in scope (a reviewer or
 * an auditor): they read the run itself, and fall back to the outline only if it is refused.
 * Anyone else reads the outline first and the run only when the outline says they may, so a
 * requester sees their own request and nobody's read is refused. A Studio without the
 * outline is read as before. Any other failure is passed on unchanged.
 */
export async function readRunOrOutline<R>(
  read: Read,
  runId: string,
  contentRole = false,
): Promise<{ run: R; outline?: undefined } | { run?: undefined; outline: RunOutline }> {
  const full = async () => ({ run: await read<R>(`/runs/${runId}`) });
  const outlined = async () =>
    outlineFromJson(await read<unknown>(`/runs/${runId}/outline`), runId);
  if (!contentRole) {
    let outline: RunOutline | null;
    try {
      outline = await outlined();
    } catch {
      return full();
    }
    if (!outline) return full();
    return outline.content.visible ? full() : { outline };
  }
  try {
    return await full();
  } catch (failure) {
    const status = (failure as { statusCode?: unknown } | null)?.statusCode;
    if (status !== 403) throw failure;
    const outline = await outlined();
    if (!outline || outline.content.visible) throw failure;
    return { outline };
  }
}

const DECIDED: Record<OutlineDecision["status"], string> = {
  pending: "Waiting for a reviewer",
  approved: "Approved",
  rejected: "Returned",
  expired: "Expired before a decision",
};

export function decisionWords(decision: OutlineDecision | null): string {
  if (!decision) return "No review in this run";
  const words = DECIDED[decision.status];
  if (!decision.decided_by) return words;
  return `${words} by ${decision.decided_by}${decision.decided_at ? ` at ${decision.decided_at}` : ""}`;
}

export function outlineStepWords(step: OutlineStep): string {
  const parts = [step.label, step.status];
  if (step.outcome) parts.push(`route ${step.outcome}`);
  else if (step.code) parts.push(step.code);
  return parts.join(" · ");
}
