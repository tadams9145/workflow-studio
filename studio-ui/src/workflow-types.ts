import type {
  CertifiedTypeDefinition,
  Draft,
  JsonValue,
  TypePin,
} from "./types";

/** Reads and creates through the certified workflow type routes. */
export type TypesApi = <T>(
  path: string,
  method?: string,
  body?: unknown,
) => Promise<T>;

/** One offered type as the list of types gives it. */
export interface OfferedType {
  id: string;
  version: number;
  label: string;
  noun: string;
  description: string;
  pin: TypePin;
}
export interface Choice {
  value: string;
  label: string;
}
/** One value a requester, or the author of an example case, fills in. */
export interface FormField {
  name: string;
  label: string;
  kind: "text" | "decimal" | "choice";
  default: string;
  choices: Choice[];
}
/** A value in the review packet that an example case may state an expectation for. */
export interface ObservedField {
  name: string;
  label: string;
  path: string[];
  choices: Choice[];
}
export type CaseAction = "approve" | "reject";
export type CaseOutcome = "approved" | "returned";
/** A made-up request, the reviewer's action, and what the workflow should then do. */
export interface TypeCase {
  name: string;
  form?: Record<string, string> | null;
  inputs?: Record<string, JsonValue> | null;
  action: CaseAction;
  expected_outcome: CaseOutcome;
  expected: Record<string, string>;
}
/** One offered type in full: its definition, request form, observed values and cases. */
export interface WorkflowType {
  definition: CertifiedTypeDefinition;
  pin: TypePin;
  form: FormField[];
  observed: ObservedField[];
  cases: TypeCase[];
  access: string[];
}
/** The types this Studio offers, and the full record of each one this person may read. */
export interface TypeCatalog {
  offered: OfferedType[];
  types: WorkflowType[];
}

/** Reads the offered types and each type's full record. A type that cannot be read is left out. */
export async function readTypeCatalog(api: TypesApi): Promise<TypeCatalog> {
  const offered = await api<OfferedType[]>("/workflow-types");
  const types = await Promise.all(
    offered.map((item) =>
      api<WorkflowType>(
        `/workflow-types/${encodeURIComponent(item.id)}`,
      ).catch(() => null),
    ),
  );
  return {
    offered,
    types: types.filter((item): item is WorkflowType => item !== null),
  };
}

const samePin = (a: TypePin, b: TypePin) =>
  a.id === b.id && a.version === b.version && a.digest === b.digest;

function pinOf(spec: { certified_type?: unknown }): TypePin | undefined {
  const pin = spec.certified_type;
  return pin && typeof pin === "object" && !Array.isArray(pin)
    ? (pin as TypePin)
    : undefined;
}

/** True when the draft carries a pin naming a certified type. */
export function hasPin(spec: { certified_type?: unknown }): boolean {
  const pin = pinOf(spec);
  return !!pin && typeof pin.id === "string" && pin.id.length > 0;
}

/** The workflow IDs the offered types reserve. */
export function reservedIds(catalog: TypeCatalog): string[] {
  return catalog.types
    .map((item) => item.definition.workflow_id)
    .filter((id): id is string => typeof id === "string");
}

/** The offered type a draft belongs to: the one its pin names exactly, or the one reserving its ID. */
export function draftType(
  catalog: TypeCatalog | null,
  spec: { id: unknown; certified_type?: unknown } | null | undefined,
): WorkflowType | undefined {
  if (!catalog || !spec) return undefined;
  const pin = pinOf(spec);
  if (pin) return catalog.types.find((item) => samePin(item.pin, pin));
  return catalog.types.find(
    (item) =>
      item.definition.workflow_id !== null &&
      item.definition.workflow_id === spec.id,
  );
}

/** Creates a draft of one type with its pin and starting cases. */
export function createTypedDraft(
  api: TypesApi,
  typeId: string,
  body: { id: string; name: string; optional: string[] },
): Promise<Draft> {
  return api<Draft>(
    `/workflow-types/${encodeURIComponent(typeId)}/workflows`,
    "POST",
    body,
  );
}

/**
 * The offered types as read for one identity. Each read is numbered, and only the latest read
 * for the identity on screen may change what is held, so an older or another person's answer
 * never replaces it.
 */
export interface TypeReads {
  identity: string;
  latest: number;
  status: "loading" | "read" | "failed";
  catalog: TypeCatalog | null;
}

export const noTypeReads: TypeReads = {
  identity: "",
  latest: 0,
  status: "loading",
  catalog: null,
};

export function startTypeRead(
  state: TypeReads,
  identity: string,
  number: number,
): TypeReads {
  if (state.identity !== identity)
    return { identity, latest: number, status: "loading", catalog: null };
  // While the types are read again, what was read stays on screen.
  return {
    ...state,
    latest: number,
    status: state.catalog && state.status === "read" ? "read" : "loading",
  };
}

export function finishTypeRead(
  state: TypeReads,
  identity: string,
  number: number,
  outcome: { catalog: TypeCatalog } | { failed: true },
): TypeReads {
  if (state.identity !== identity || state.latest !== number) return state;
  return "catalog" in outcome
    ? { ...state, status: "read", catalog: outcome.catalog }
    : { ...state, status: "failed" };
}

/** The types read for this identity, or null when none have been. */
export function catalogFor(state: TypeReads, identity: string): TypeCatalog | null {
  return state.identity === identity ? state.catalog : null;
}

const PRICING_WORKFLOW_ID = "finance-acr-demo-v1";

/**
 * How a draft with a type pin may be opened: once its type is resolved for the person signed
 * in ("typed"), not before ("loading"), and not at all when the types could not be read
 * ("failed") or do not include its type ("not-offered"). A draft without a pin, and the
 * pricing review, which keeps its own screens, are "none".
 */
export function pinnedView(
  spec: { id: unknown; certified_type?: unknown },
  state: TypeReads,
  identity: string,
): "none" | "loading" | "typed" | "failed" | "not-offered" {
  if (!hasPin(spec) || spec.id === PRICING_WORKFLOW_ID) return "none";
  if (state.identity !== identity) return "loading";
  if (draftType(state.catalog, spec)) return "typed";
  if (state.status === "loading") return "loading";
  return state.status === "failed" ? "failed" : "not-offered";
}
