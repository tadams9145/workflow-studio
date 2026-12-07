import { runStatus } from "../../packages/eva-workflow-client/src/wire";
import type { Run } from "./types";
import { refusal } from "./type-refusals";
import type { FormField, TypesApi } from "./workflow-types";

/**
 * A request for a typed workflow: the type's form values, sent to one active version. The
 * server builds the workflow's inputs from the form; a retry sends the same values and key.
 */

export type FormValues = Record<string, string>;
export interface TypeRequestBody {
  form: FormValues;
  idempotency_key: string;
}
export interface TypeIntent {
  releaseId: string;
  body: TypeRequestBody;
}

export function formDefaults(fields: readonly FormField[]): FormValues {
  return Object.fromEntries(fields.map((field) => [field.name, field.default]));
}

/** Every field of the form, trimmed, and nothing else. Whether a value is allowed is the server's to say. */
export function requestBody(
  fields: readonly FormField[],
  values: FormValues,
  key: string,
): TypeRequestBody {
  return {
    form: Object.fromEntries(
      fields.map((field) => [field.name, (values[field.name] ?? "").trim()]),
    ),
    idempotency_key: key,
  };
}

/** The form's values as a body carries them; a field it leaves out takes its default. */
export function valuesFromBody(
  fields: readonly FormField[],
  body: { form: FormValues },
): FormValues {
  return Object.fromEntries(
    fields.map((field) => [field.name, body.form[field.name] ?? field.default]),
  );
}

/** A request for one version, with the key given when Submit was pressed, or a new one. */
export function createTypeIntent(
  releaseId: string,
  fields: readonly FormField[],
  values: FormValues,
  key: string = crypto.randomUUID(),
): TypeIntent {
  return {
    releaseId,
    body: requestBody(fields, values, key),
  };
}

export function submitTypeIntent(api: TypesApi, intent: TypeIntent): Promise<Run> {
  return api<Run>(
    `/releases/${encodeURIComponent(intent.releaseId)}/requests`,
    "POST",
    intent.body,
  );
}

export interface RequestFailure {
  /** No answer could be read as a refusal, so the request may have been recorded; only a retry is offered. */
  lost: boolean;
  /** The server definitely refused it; a new request may be started from its values. */
  startNew: boolean;
  message: string;
}

export const LOST_ACKNOWLEDGEMENT =
  "The request acknowledgement is unavailable. Retry the same request to recover its status.";

/**
 * What a failed send means for the requester. Only what the client classes as a rejection is
 * a definite refusal, and on this route a type that cannot be used as well; anything else,
 * an unreadable answer included, may have been recorded and is retried exactly.
 *
 * A refused retry settles nothing. The Studio checks the session, the permission, the version,
 * the type and the form before it looks for the request already stored under the key, so a
 * retry can be refused although the first send was accepted and started a run. The request
 * stays unknown, keeps its key and offers only the same request again, with the refusal's words.
 */
export function requestFailure(failure: unknown, retry = false): RequestFailure {
  const outcome =
    failure && typeof failure === "object"
      ? (failure as { outcome?: unknown }).outcome
      : undefined;
  const told = refusal(failure);
  if (outcome === "rejected" || told.code === "certified_type_unavailable")
    return retry
      ? { lost: true, startNew: false, message: told.message }
      : { lost: false, startNew: true, message: told.message };
  return { lost: true, startNew: false, message: LOST_ACKNOWLEDGEMENT };
}

/** The values a new request starts from: those of the request that was refused, if any. */
export function valuesForNewRequest(
  fields: readonly FormField[],
  refused: TypeIntent | null,
  values: FormValues,
): FormValues {
  return refused ? valuesFromBody(fields, refused.body) : values;
}

/**
 * What the form offers: a new request when nothing is prepared; the exact prepared request,
 * with its key, while its outcome is unknown; and after a definite refusal only a new request,
 * so a refused key is never sent again, least of all with changed values.
 */
export function requestActions(
  prepared: boolean,
  failure: RequestFailure | null,
): { submit: boolean; retry: boolean; startNew: boolean } {
  if (!prepared) return { submit: true, retry: false, startNew: false };
  if (failure && !failure.lost) return { submit: false, retry: false, startNew: true };
  return { submit: false, retry: true, startNew: false };
}

/**
 * The answer to a request, if it is a run: an id that is a non-blank string with no space
 * around it, and one of the run statuses the client knows. Anything else leaves the outcome
 * unknown.
 */
export function acceptedRun(answer: unknown): Run | null {
  if (!answer || typeof answer !== "object" || Array.isArray(answer)) return null;
  const { id, status } = answer as { id?: unknown; status?: unknown };
  return typeof id === "string" && id !== "" && id.trim() === id && runStatus(status)
    ? (answer as Run)
    : null;
}

/** The values a request is asked for with: exactly the ones it will send, trimmed. */
export function askedValues(fields: readonly FormField[], values: FormValues): FormValues {
  return requestBody(fields, values, "").form;
}

/** The active-version error is shown only while the request form itself is. */
export function showLookupError(canSubmit: boolean, answered: boolean, error: string): string {
  return canSubmit && !answered ? error : "";
}
