import { parseWireJson } from "../../../packages/workflow-studio-client/src/canonical.js";
import type { Draft, FieldSpec, Workflow } from "@/types";
import { authoringWire, validWorkflowId } from "@/workflow-authoring";

export type InputEdits = {
  fields: FieldSpec[];
  example: string;
  schema: string | null;
};

type DraftChanges = { changed: Partial<Workflow>; removed: string[] };

export type DraftEdits = {
  id: string;
  revision: number;
  savedAt: string;
  changes: DraftChanges | null;
  inputs: InputEdits | null;
};

const storageKey = "workflow-studio.draft-edits.v1";

type TabStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;

function tabStorage(): TabStorage | undefined {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

export function clearDraftEdits(storage = tabStorage()): void {
  try {
    storage?.removeItem(storageKey);
  } catch {
    // Storage may be unavailable in a private or restricted tab.
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

export function readDraftEdits(
  owner: string,
  storage = tabStorage(),
): DraftEdits | null {
  try {
    const text = storage?.getItem(storageKey);
    if (!text) return null;
    const saved = parseWireJson(text) as {
      owner?: unknown;
      edits?: DraftEdits;
    } | null;
    const edits = saved?.edits;
    if (
      !owner ||
      saved?.owner !== owner ||
      !edits ||
      typeof edits.id !== "string" ||
      !validWorkflowId(edits.id) ||
      typeof edits.savedAt !== "string" ||
      !Number.isSafeInteger(edits.revision) ||
      edits.revision < 0 ||
      (edits.changes !== null &&
        (!record(edits.changes?.changed) ||
          !Array.isArray(edits.changes.removed) ||
          edits.changes.removed.some((key) => typeof key !== "string"))) ||
      (edits.inputs !== null &&
        (!Array.isArray(edits.inputs?.fields) ||
          typeof edits.inputs.example !== "string" ||
          (edits.inputs.schema !== null &&
            typeof edits.inputs.schema !== "string"))) ||
      (!edits.changes && !edits.inputs)
    ) {
      clearDraftEdits(storage);
      return null;
    }
    return edits;
  } catch {
    clearDraftEdits(storage);
    return null;
  }
}

function sameBase(
  draft: Draft,
  id: string,
  revision: number,
  savedAt: string,
): boolean {
  return (
    draft.spec.id === id &&
    draft.revision === revision &&
    draft.saved_at === savedAt
  );
}

/** Store only the edited draft fields and staged inputs, retaining exact wire numbers. */
export function draftEdits(
  draft: Draft,
  saved: readonly Draft[],
  dirty: boolean,
  inputs: InputEdits | null,
): DraftEdits {
  const { spec, revision, saved_at: savedAt } = draft;
  const id = spec.id;
  const current =
    revision > 0
      ? saved.find((item) => sameBase(item, id, revision, savedAt))?.spec
      : undefined;
  const baseline: Record<string, unknown> = current ? { ...current } : {};
  const entries = Object.entries(spec).filter(
    ([, value]) => value !== undefined,
  );
  const present = new Set(entries.map(([key]) => key));
  return {
    id,
    revision,
    savedAt,
    changes: dirty
      ? {
          changed: Object.fromEntries(
            entries.filter(
              ([key, value]) =>
                key !== "id" &&
                (baseline[key] === undefined ||
                  authoringWire(value) !== authoringWire(baseline[key])),
            ),
          ),
          removed: Object.keys(baseline).filter(
            (key) => key !== "id" && !present.has(key),
          ),
        }
      : null,
    inputs,
  };
}

export function keepDraftEdits(
  owner: string,
  edits: DraftEdits,
  storage = tabStorage(),
): void {
  if (!owner || (!edits.changes && !edits.inputs)) return;
  try {
    storage?.setItem(storageKey, authoringWire({ owner, edits }));
  } catch {
    // An unavailable or full store must not interrupt editing.
  }
}

/** Recover only against the visible base revision, or an ID that still has no saved draft. */
export function restoreDraftEdits(
  edits: DraftEdits,
  saved: readonly Draft[],
): Draft | null {
  const current = saved.find((item) => item.spec.id === edits.id);
  if (
    edits.revision === 0
      ? !!current
      : !current || !sameBase(current, edits.id, edits.revision, edits.savedAt)
  )
    return null;
  const removed = new Set(edits.changes?.removed);
  const baseline = Object.fromEntries(
    Object.entries(current?.spec ?? {}).filter(([key]) => !removed.has(key)),
  );
  const spec = { ...baseline, ...edits.changes?.changed, id: edits.id };
  if (
    typeof spec.name !== "string" ||
    !Array.isArray(spec.inputs) ||
    !Array.isArray(spec.nodes) ||
    !Array.isArray(spec.edges)
  )
    return null;
  return {
    spec: spec as Workflow,
    revision: edits.revision,
    saved_at: edits.savedAt,
  };
}
