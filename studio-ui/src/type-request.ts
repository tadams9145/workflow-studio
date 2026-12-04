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

export function createTypeIntent(
  releaseId: string,
  fields: readonly FormField[],
  values: FormValues,
): TypeIntent {
  return {
    releaseId,
    body: requestBody(fields, values, crypto.randomUUID()),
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
  /** No answer arrived, so the request may have been recorded; only a retry is offered. */
  lost: boolean;
  /** The server refused the values; nothing was recorded and the form may be changed. */
  editAgain: boolean;
  /** The server refused this prepared request; a new one may be started. */
  startNew: boolean;
  message: string;
}

export const LOST_ACKNOWLEDGEMENT =
  "The request acknowledgement is unavailable. Retry the same request to recover its status.";

/** What a failed submission means for the requester. */
export function requestFailure(failure: unknown): RequestFailure {
  const status =
    failure && typeof failure === "object"
      ? (failure as { statusCode?: unknown }).statusCode
      : undefined;
  if (typeof status !== "number" || status < 400 || status >= 500)
    return { lost: true, editAgain: false, startNew: false, message: LOST_ACKNOWLEDGEMENT };
  const told = refusal(failure);
  const editAgain = told.code === "invalid_inputs";
  return { lost: false, editAgain, startNew: !editAgain, message: told.message };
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
