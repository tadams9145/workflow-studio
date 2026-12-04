/**
 * The words a person reads when a certified type route refuses, and which field the refusal
 * concerns. A refusal whose server message carries details the person needs (which case,
 * which blocker) keeps that message; a refusal with nothing more to say gets fixed words.
 */

/** The part of a screen a refusal concerns, so it can be shown beside that part. */
export type RefusalField = "type" | "id" | "optional" | "cases" | "form";

export interface Refusal {
  code: string | null;
  field: RefusalField | null;
  message: string;
}

const CODE = /^[a-z][a-z0-9_]{0,63}$/;
/** What the client's error says when the server's code is not one it lists. */
const UNNAMED = new Set(["request_failed", "invalid_response"]);

/** The refusal code the client's error carries, or null when it names none it knows. */
export function refusalCode(failure: unknown): string | null {
  if (!failure || typeof failure !== "object") return null;
  const { code } = failure as { code?: unknown };
  return typeof code === "string" && !UNNAMED.has(code) && CODE.test(code) ? code : null;
}

type Wording = {
  field?: RefusalField;
  /** Fixed words, or words placed before the server's own message. */
  words?: string;
  before?: string;
};

const wording: Record<string, Wording> = {
  certified_type_unavailable: {
    field: "type",
    words: "This workflow type is no longer offered here, so it cannot be used.",
  },
  workflow_exists: {
    field: "id",
    words: "A workflow already uses this ID. Choose another ID.",
  },
  workflow_mismatch: {
    field: "id",
    words: "This type accepts only its own workflow ID.",
  },
  invalid_variant: {
    field: "optional",
    words:
      "This type does not accept that set of optional blocks. Choose another set.",
  },
  permission_denied: {
    words: "Your role cannot do this. The server checks current permissions.",
  },
  type_invalid_cases: { field: "cases" },
  type_rehearsal_failed: {},
  invalid_workflow: {},
  draft_conflict: {
    words:
      "The draft changed in another window. Reload it before working with cases.",
  },
  type_results_changed: {
    words: "The case results changed. Read them again before confirming.",
  },
  type_summary_changed: {
    words: "The summary changed. Read it again before confirming.",
  },
  type_cases_failing: { before: "The summary cannot be confirmed yet." },
  type_cases_required: { before: "This workflow cannot be submitted yet." },
  type_evidence_unavailable: {
    words:
      "This version has no case evidence, so it cannot be activated. Submit it again from the case panel.",
  },
  independent_activator_required: {
    words:
      "Another person must activate this version, because you wrote or submitted it.",
  },
  idempotency_conflict: {
    words:
      "This request was already sent with different values. Start a new request.",
  },
  invalid_inputs: {
    field: "form",
    words: "Use values allowed by the request form.",
  },
  release_inactive: {
    words:
      "This version is no longer active, so nothing was submitted. Start a new request to use the active version.",
  },
};

/** What to show for one failed request to a certified type route. */
export function refusal(failure: unknown): Refusal {
  const code = refusalCode(failure);
  const server =
    failure instanceof Error && failure.message.trim()
      ? failure.message.trim()
      : "The request could not be completed.";
  const known = code ? wording[code] : undefined;
  const message = known?.words
    ? known.words
    : known?.before
      ? `${known.before} ${server}`
      : server;
  return { code, field: known?.field ?? null, message };
}

/**
 * True when a read was refused for the person signed in: a type's read rule answers 403, and a
 * draft or record it hides answers as if it did not exist. Such a read is not tried again.
 */
export function readRefused(failure: unknown): boolean {
  if (!failure || typeof failure !== "object") return false;
  const { statusCode, code } = failure as { statusCode?: unknown; code?: unknown };
  return statusCode === 403 || (statusCode === 404 && code === "unavailable");
}

/** The plain state shown for something the person signed in may not read. */
export function cannotOpen(thing: string): string {
  return `${thing} could not be opened with the current workspace and identity.`;
}
