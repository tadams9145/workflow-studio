import {
  builtinTypes,
  sameValue,
} from "../../packages/workflow-studio-client/src/certified-types";
import { runStatus } from "../../packages/workflow-studio-client/src/wire";
import type {
  CertifiedTypeDefinition,
  FrozenRelease,
  Run,
  TypePin,
} from "./types";
import { refusal } from "./type-refusals";
import type { FormField, TypesApi } from "./workflow-types";

type AdmissionMode = "pricing" | "generic";
type Admission = { admission_mode?: unknown };

// Only the reviewed pins support source admission and the six-field projection.
const sourcePins = new Map([
  [2, "d0da76ee6b9b9cf08e1457ceaeb9f22d62a14731ad6df15c2c49983a930649d5"],
  [3, "abd22310dc28595adc2438511a4a5f20bbc2d50dd875c0bad83ce7b235df0433"],
]);
const historicalPins = new Map([
  [2, "86eb81e87cca07268f3ffc9449f382fd4174df398b56645f9a72ab43bb743936"],
  [3, "a3f69b0c56c9eacfe1b56138f8a14adda3c9eb00c08877e1bdcfc8af688f072f"],
]);

export function historicalPricingRelease(
  material: FrozenRelease["material"],
): boolean {
  const pin = material.spec.certified_type;
  return (
    pin?.id === "pricing-review" &&
    typeof pin.digest === "string" &&
    historicalPins.get(pin.version) === pin.digest
  );
}

export function admissionMode(
  type: Admission & {
    pin: TypePin;
    definition?: Pick<
      CertifiedTypeDefinition,
      "id" | "version" | "capabilities"
    > &
      Admission;
  },
): AdmissionMode | null {
  const { pin, definition } = type;
  if (
    !pin ||
    !pin.id ||
    !Number.isSafeInteger(pin.version) ||
    pin.version < 1 ||
    !/^[a-f0-9]{64}$/.test(pin.digest) ||
    (definition &&
      (definition.id !== pin.id || definition.version !== pin.version))
  )
    return null;
  const pricing = pin.id === "pricing-review" && pin.version !== 1;
  const expected = pricing ? "pricing" : "generic";
  const capability = definition?.capabilities;
  if (
    [
      type.admission_mode,
      definition?.admission_mode,
      capability?.admission_mode,
    ].some((mode) => mode !== undefined && mode !== expected)
  )
    return null;
  if (!pricing) return capability === undefined ? "generic" : null;
  return sourcePins.get(pin.version) === pin.digest &&
    capability?.schema_version === 1 &&
    capability.admission_mode === "pricing" &&
    capability.result_projection === "pricing-approved-v1" &&
    capability.result_digest ===
      "22a732a90e32f2d507e53aae7e3fc9b898c69670c72c5bb1b60958dfc1f30f92"
    ? "pricing"
    : null;
}

// The original Finance workflow can predate explicit pins. Its ID is reserved
// by the shipped definition, even when the release carries no definition.
const dossierType = builtinTypes().find(
  ({ pin }) => pin.id === "pricing-review" && pin.version === 1,
);

export function dossierPricingRelease(
  material: FrozenRelease["material"],
): boolean {
  return (
    !!dossierType && material.spec.id === dossierType.definition.workflow_id
  );
}

/** The contract has passed parseReleaseContract. Caller projects must also
 * be declared by the pinned type. Pricing uses its own request path. */
export function projectAccess(
  material: FrozenRelease["material"],
  language: "python" | "typescript",
  profile: "local" | "application",
): AdmissionMode | null {
  const pin = material.spec.certified_type;
  if (dossierPricingRelease(material)) {
    if (language !== "python" || profile !== "local") return null;
    if (pin && (!sameValue(pin, dossierType?.pin) || !material.certified_type))
      return null;
  } else if (pin?.id === "pricing-review" && pin.version === 1) return null;
  if (!pin) return material.certified_type ? null : "generic";
  const mode = admissionMode({ pin, definition: material.certified_type });
  if (mode === "generic") return mode;
  const targets = material.certified_type?.capabilities?.caller_targets;
  return mode === "pricing" &&
    material.spec.example_input != null &&
    material.certified_type?.variants?.some((variant) =>
      sameValue(material.spec.example_input, variant.example_input),
    ) &&
    Array.isArray(targets) &&
    targets.includes(`${language}-${profile}`)
    ? "pricing"
    : null;
}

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

export function formInputValue(
  value: string,
  kind?: FormField["kind"],
): string {
  return kind === "choice" ? value : value.trim();
}

/**
 * Every field of the form and nothing else. A typed value is trimmed; a choice is sent exactly
 * as the type declares it, so a declared value with surrounding spaces is not changed into one
 * the server refuses. Whether a value is allowed is the server's to say.
 */
export function requestBody(
  fields: readonly FormField[],
  values: FormValues,
  key: string,
): TypeRequestBody {
  return {
    form: Object.fromEntries(
      fields.map((field) => {
        const value = values[field.name] ?? "";
        return [field.name, formInputValue(value, field.kind)];
      }),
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

export function submitTypeIntent(
  api: TypesApi,
  intent: TypeIntent,
): Promise<Run> {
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
export function requestFailure(
  failure: unknown,
  retry = false,
): RequestFailure {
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
  if (failure && !failure.lost)
    return { submit: false, retry: false, startNew: true };
  return { submit: false, retry: true, startNew: false };
}

/**
 * The answer to a request, if it is a run: an id that is a non-blank string with no space
 * around it, and one of the run statuses the client knows. Anything else leaves the outcome
 * unknown.
 */
export function acceptedRun(answer: unknown, releaseId?: string): Run | null {
  if (!answer || typeof answer !== "object" || Array.isArray(answer))
    return null;
  const { id, status, release_id } = answer as Partial<Run>;
  return typeof id === "string" &&
    id !== "" &&
    id.trim() === id &&
    runStatus(status) &&
    (releaseId === undefined ||
      (release_id === releaseId && /^run_[a-f0-9]{24}$/.test(id)))
    ? (answer as Run)
    : null;
}

/** The values a request is asked for with: exactly the ones it will send, trimmed. */
export function askedValues(
  fields: readonly FormField[],
  values: FormValues,
): FormValues {
  return requestBody(fields, values, "").form;
}

/** The active-version error is shown only while the request form itself is. */
export function showLookupError(
  canSubmit: boolean,
  answered: boolean,
  error: string,
): string {
  return canSubmit && !answered ? error : "";
}
