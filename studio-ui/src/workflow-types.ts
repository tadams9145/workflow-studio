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
  /** The workflow ID this type reserves, or null when it reserves none. */
  workflow_id: string | null;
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
/** The types this Studio offers, and the full records read so far for this person. */
export interface TypeCatalog {
  offered: OfferedType[];
  types: WorkflowType[];
}

/**
 * Reads the list of offered types. Each type's full record is read separately, only when a
 * screen needs it, with `readTypeDetail`; reservations come from the list itself.
 */
export async function readTypeCatalog(api: TypesApi): Promise<TypeCatalog> {
  const offered = await api<OfferedType[]>("/workflow-types");
  return { offered, types: [] };
}

/**
 * How screens name an offered type: its ID for the type's default (earliest) version, and
 * `id@version` for a later version offered beside it, such as `pricing-review@2`. A key with
 * no version always reads the default version, so existing names keep their meaning.
 */
export function typeKey(item: OfferedType, offered: OfferedType[]): string {
  const earlier = offered.some(
    (other) => other.id === item.id && other.version < item.version,
  );
  return earlier ? `${item.id}@${item.version}` : item.id;
}

/** The key of a type whose full record was read, or undefined when it is no longer offered. */
export function keyOfType(
  type: WorkflowType,
  offered: OfferedType[],
): string | undefined {
  const item = offered.find((candidate) => samePin(candidate.pin, type.pin));
  return item ? typeKey(item, offered) : undefined;
}

/** The type ID and, for a later version, the version a key names. */
export function parseTypeKey(key: string): { id: string; version?: number } {
  const at = key.lastIndexOf("@");
  if (at <= 0) return { id: key };
  const version = Number(key.slice(at + 1));
  return Number.isInteger(version) && version > 0
    ? { id: key.slice(0, at), version }
    : { id: key };
}

function typePath(key: string, suffix = ""): string {
  const { id, version } = parseTypeKey(key);
  const query = version === undefined ? "" : `?version=${version}`;
  return `/workflow-types/${encodeURIComponent(id)}${suffix}${query}`;
}

/** Reads one offered type's full record, by its key. */
export function readTypeDetail(
  api: TypesApi,
  typeId: string,
): Promise<WorkflowType> {
  return api<WorkflowType>(typePath(typeId));
}

const PRICING_WORKFLOW_ID = "finance-acr-demo-v1";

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

/** The workflow IDs the offered types reserve, as the types list gives them. */
export function reservedIds(catalog: TypeCatalog): string[] {
  return catalog.offered
    .map((item) => item.workflow_id)
    .filter((id): id is string => typeof id === "string");
}

/** The offered type whose full record a draft needs: the one its pin names, or that reserves its ID. */
export function neededType(
  catalog: TypeCatalog | null,
  spec: { id: unknown; certified_type?: unknown } | null | undefined,
): string | undefined {
  if (!catalog || !spec) return undefined;
  const pin = pinOf(spec);
  const keyed = (item: OfferedType | undefined) =>
    item ? typeKey(item, catalog.offered) : undefined;
  if (pin) return keyed(catalog.offered.find((item) => samePin(item.pin, pin)));
  return keyed(
    catalog.offered.find(
      (item) => item.workflow_id !== null && item.workflow_id === spec.id,
    ),
  );
}

/** The types the New workflow dialog lists beside the pricing review's own entry. */
export function dialogTypes(catalog: TypeCatalog | null): string[] {
  const offered = catalog?.offered ?? [];
  return offered
    .filter((item) => item.workflow_id !== PRICING_WORKFLOW_ID)
    .map((item) => typeKey(item, offered));
}

/** The offered type a draft belongs to: the one its pin names exactly, or the one reserving its ID. */
export function draftType(
  catalog: TypeCatalog | null,
  spec: { id: unknown; certified_type?: unknown } | null | undefined,
): WorkflowType | undefined {
  if (!catalog || !spec) return undefined;
  const pin = pinOf(spec);
  if (pin) return catalog.types.find((item) => samePin(item.pin, pin));
  const id = neededType(catalog, spec);
  const named = id === undefined ? undefined : parseTypeKey(id);
  return catalog.types.find(
    (item) =>
      item.definition.id === named?.id &&
      (named.version === undefined ||
        item.definition.version === named.version),
  );
}

/** Creates a draft of one type with its pin and starting cases. */
export function createTypedDraft(
  api: TypesApi,
  typeId: string,
  body: { id: string; name: string; optional: string[] },
): Promise<Draft> {
  return api<Draft>(typePath(typeId, "/workflows"), "POST", body);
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
  /** Types whose full record could not be read since the list was last read. */
  failed: string[];
}

export const noTypeReads: TypeReads = {
  identity: "",
  latest: 0,
  status: "loading",
  catalog: null,
  failed: [],
};

export function startTypeRead(
  state: TypeReads,
  identity: string,
  number: number,
): TypeReads {
  if (state.identity !== identity)
    return {
      identity,
      latest: number,
      status: "loading",
      catalog: null,
      failed: [],
    };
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
  if (!("catalog" in outcome)) return { ...state, status: "failed" };
  // Records already read stay while their type is still offered; failures are tried again.
  const offered = outcome.catalog.offered;
  const given = outcome.catalog.types;
  const kept = [
    ...given,
    ...(state.catalog?.types ?? []).filter(
      (type) => !given.some((item) => samePin(item.pin, type.pin)),
    ),
  ].filter((type) => offered.some((item) => samePin(item.pin, type.pin)));
  return {
    ...state,
    status: "read",
    catalog: { offered, types: kept },
    failed: [],
  };
}

/**
 * True when a record read while list read `number` was the latest may still be used: that list
 * is still the latest, it has been read, and it offers exactly the record's pin.
 */
function recordCurrent(
  state: TypeReads,
  identity: string,
  number: number,
  pin?: TypePin,
) {
  if (state.identity !== identity || state.latest !== number) return false;
  if (state.status !== "read" || !state.catalog) return false;
  return !pin || state.catalog.offered.some((item) => samePin(item.pin, pin));
}

/** Adds one type's full record, read for `identity` while list read `number` was the latest. */
export function addTypeDetail(
  state: TypeReads,
  identity: string,
  number: number,
  type: WorkflowType,
): TypeReads {
  if (!recordCurrent(state, identity, number, type.pin) || !state.catalog)
    return state;
  const types = [
    ...state.catalog.types.filter((item) => !samePin(item.pin, type.pin)),
    type,
  ];
  return { ...state, catalog: { ...state.catalog, types } };
}

/** Records that one type's full record could not be read for the same latest list read. */
export function failTypeDetail(
  state: TypeReads,
  identity: string,
  number: number,
  typeId: string,
): TypeReads {
  if (!recordCurrent(state, identity, number) || state.failed.includes(typeId))
    return state;
  const offered = state.catalog?.offered ?? [];
  if (!offered.some((item) => typeKey(item, offered) === typeId)) return state;
  return { ...state, failed: [...state.failed, typeId] };
}

/** The types read for this identity, or null when none have been. */
export function catalogFor(
  state: TypeReads,
  identity: string,
): TypeCatalog | null {
  return state.identity === identity ? state.catalog : null;
}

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
  if (state.status === "failed") return "failed";
  const needed = neededType(state.catalog, spec);
  if (!needed) return "not-offered";
  // Offered, and its full record is being read or could not be.
  return state.failed.includes(needed) ? "failed" : "loading";
}
