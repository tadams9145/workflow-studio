import type { Run, Workflow } from "./types";
import type { WorkflowType } from "./workflow-types";

/** The pricing review keeps its own run details; its ID is reserved by its type. */
const PRICING_WORKFLOW_ID = "finance-acr-demo-v1";

/** True for the frozen workflow of a release of a certified type other than the pricing review. */
export function typedRelease(
  spec: Pick<Workflow, "id" | "certified_type"> | undefined,
): boolean {
  return !!spec?.certified_type && spec.id !== PRICING_WORKFLOW_ID;
}

/** The saved result, field by field. Nothing is listed until a result has been saved. */
export function savedFields(
  run: Pick<Run, "status"> & { result?: Run["result"] },
): { name: string; value: string }[] {
  const fields = run.status === "completed" ? run.result?.fields : undefined;
  if (!fields) return [];
  return Object.entries(fields).map(([name, value]) => ({
    name,
    value: typeof value === "string" ? value : JSON.stringify(value),
  }));
}

type Described = { definition: Pick<WorkflowType["definition"], "label" | "roles"> };

/** What the AI draft is called on screen: its block's label, marked as a draft. */
export function draftLabel(type: Described | undefined): string {
  const role = type?.definition.roles.find((item) => item.ai_draft);
  return role ? `${role.label} (draft)` : "AI draft";
}

/** Said beside the AI draft in run details, to whoever is reading them. */
export const DRAFT_NOTE =
  "Written by AI and shown for the review. It was left out of the saved result.";

export function historyTitle(type: Described | undefined): string {
  return `${type?.definition.label ?? "Certified workflow"} step history`;
}

/**
 * Which run details a run gets: the pricing review's, another kind's, or none yet. A run with
 * a pricing dossier waits until its release has been looked up (`checked`) and found to be, or
 * not to be, the pricing review's (`pricing`), so only one kind is ever drawn and read.
 */
export function historyKind(
  run: { release_id: string; inputs?: Record<string, unknown> | null },
  checked: string | undefined,
  pricing: string | undefined,
): "pricing" | "other" | "unknown" {
  if (!run.inputs?.dossier) return "other";
  if (checked !== run.release_id) return "unknown";
  return pricing === run.release_id ? "pricing" : "other";
}
