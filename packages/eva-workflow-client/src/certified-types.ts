// Certified workflow types: which type governs a workflow, and how far a workflow
// may depart from it. This follows `eva_workflow_sdk.certified_types` rule for rule,
// so a release or a bundle is refused here exactly when the Python SDK refuses it.
// Reading a definition from its wire form is in release-contract.ts.

import { canonicalJson, parseWireJson, wireEntries } from "./canonical.js";
import { shippedTypes } from "./certified-types.generated.js";
import type {
  CertifiedTypeDefinition,
  JsonValue,
  Operation,
  Step,
  TypePin,
  TypeRole,
  Workflow,
} from "./types.js";

/** A validated definition and the pin a workflow of that type carries. */
export type CertifiedType = {
  readonly pin: TypePin;
  readonly definition: CertifiedTypeDefinition;
};

/** A way a workflow departs from its type. The Studio words these; the client counts them. */
export type TypeIssue = {
  code: string;
  node_id: string | null;
  field: string | null;
};

export type Reviewed = {
  fields: Record<string, JsonValue>;
  origins: Record<string, string>;
};

/** The review packet field that carries the one labelled AI draft. No block maps into it. */
export const aiDraftField = "ai_summary";

/** A workflow names a certified type that is unknown, ambiguous or not the pinned one. */
export class TypeUnavailable extends Error {}

// Origins the shared policy admits as not written by AI. Any other producer is a draft.
const trustedOrigins: readonly unknown[] = [
  "caller",
  "synthetic_source",
  "derived",
  "human_decision",
];
const deterministicConnections: readonly unknown[] = [
  "snowflake-fixture",
  "azure-function-fixture",
  "synthetic-fixture",
];

/** Freeze plain JSON all the way down, through containers that are already frozen. */
export function deepFreeze<Value>(value: Value): Value {
  if (value && typeof value === "object") {
    for (const item of Object.values(value)) deepFreeze(item);
    Object.freeze(value);
  }
  return value;
}

// The shipped definitions are read once from their canonical text, so each number keeps
// the form its digest covers, and frozen, so no caller can change what a check uses.
const shipped: readonly CertifiedType[] = deepFreeze(
  shippedTypes.map(({ id, version, digest, definition }) => ({
    pin: { id, version, digest },
    definition: parseWireJson(definition) as CertifiedTypeDefinition,
  })),
);

/**
 * Every certified type that reserves a workflow ID, as shipped with this package. A
 * workflow with a reserved ID is governed by its type wherever it is checked.
 */
export function builtinTypes(): readonly CertifiedType[] {
  return shipped;
}

function samePin(left: TypePin, right: TypePin): boolean {
  return (
    left.id === right.id &&
    left.version === right.version &&
    left.digest === right.digest
  );
}

/**
 * Return the certified type a workflow belongs to, or undefined for an uncertified one.
 * A pin that names an unknown type, a different version of a known one, or a type other
 * than the one that reserves this workflow's ID is refused, never ignored. So are two
 * types that reserve the same workflow ID.
 */
export function applicable(
  spec: Workflow,
  known: Iterable<CertifiedType>,
): CertifiedType | undefined {
  const types: CertifiedType[] = [];
  for (const kind of known) {
    // One definition given twice is still one type; the later copy is the one used.
    const index = types.findIndex((item) => samePin(item.pin, kind.pin));
    if (index < 0) types.push(kind);
    else types[index] = kind;
  }
  const reserving = types.filter(
    (kind) => kind.definition.workflow_id === spec.id,
  );
  if (reserving.length > 1)
    throw new TypeUnavailable(
      "More than one certified type reserves this workflow ID.",
    );
  const reserved = reserving[0];
  const pin = spec.certified_type;
  if (pin == null) return reserved;
  const pinned = types.find((kind) => samePin(kind.pin, pin));
  if (!pinned || (reserved && reserved !== pinned))
    throw new TypeUnavailable(
      "This workflow's certified type is not available here.",
    );
  if (
    pinned.definition.workflow_id !== null &&
    pinned.definition.workflow_id !== spec.id
  )
    throw new TypeUnavailable(
      "This certified type accepts a different workflow ID.",
    );
  return pinned;
}

/**
 * Return the definition carried with a workflow as the types known for checking it. A
 * pinned workflow travels with exactly the definition its pin names, and a workflow with
 * no pin with none. A workflow governed through a reserved ID alone carries nothing.
 */
export function carriedTypes(
  spec: Workflow,
  kind: CertifiedType | undefined,
): CertifiedType[] {
  const pin = spec.certified_type;
  if (
    (pin == null) !== (kind === undefined) ||
    (kind && !samePin(kind.pin, pin!))
  )
    throw new TypeUnavailable(
      "Carry exactly the certified type this workflow is pinned to.",
    );
  return kind ? [kind] : [];
}

/** The type that governs a workflow among the definitions given and the built-in ones. */
export function governingType(
  spec: Workflow,
  types: Iterable<CertifiedType> = [],
): CertifiedType | undefined {
  return applicable(spec, [...types, ...shipped]);
}

/**
 * Compare two JSON values as the Python SDK compares them: 1, 1.0 and true are one
 * value, and so are 0, 0.0 and false. Every other value equals only itself.
 */
export function sameValue(left: unknown, right: unknown): boolean {
  const numeric = (value: unknown): value is number | boolean =>
    typeof value === "number" || typeof value === "boolean";
  if (numeric(left) || numeric(right))
    return numeric(left) && numeric(right) && Number(left) === Number(right);
  if (left === null || right === null || typeof left !== "object")
    return left === right;
  if (typeof right !== "object") return false;
  if (Array.isArray(left) || Array.isArray(right))
    return (
      Array.isArray(left) &&
      Array.isArray(right) &&
      left.length === right.length &&
      left.every((item, index) => sameValue(item, right[index]))
    );
  const first = left as Record<string, unknown>;
  const second = right as Record<string, unknown>;
  const keys = Object.keys(first);
  return (
    keys.length === Object.keys(second).length &&
    keys.every(
      (key) => Object.hasOwn(second, key) && sameValue(first[key], second[key]),
    )
  );
}

/** Name the one text field an AI draft operation returns, or nothing if it has none. */
export function draftOutput(operation: Operation): string | undefined {
  const [field] = operation.outputs;
  return operation.outputs.length === 1 &&
    field.type === "string" &&
    !field.nullable &&
    field.required !== false
    ? field.name
    : undefined;
}

/** Whether an operation on this connection writes an AI draft. */
export function writesDraft(connection: unknown): boolean {
  return !deterministicConnections.includes(connection);
}

/**
 * Hold the operations a workflow would run to the type's AI policy: the block marked as
 * the AI draft, and no other, runs an operation that writes a draft of one text field.
 */
export function checkParts(
  kind: CertifiedType,
  catalog: ReadonlyMap<string, Operation>,
): TypeIssue[] {
  const issues: TypeIssue[] = [];
  for (const role of kind.definition.roles) {
    const operation = catalog.get(role.operation ?? "");
    if (!operation) continue;
    const drafts = writesDraft(operation.connection);
    if (
      drafts !== role.ai_draft ||
      (drafts && draftOutput(operation) === undefined)
    )
      issues.push(issue(`${kind.definition.code_prefix}_part_origin`));
  }
  return issues;
}

function issue(
  code: string,
  node_id: string | null = null,
  field: string | null = null,
): TypeIssue {
  return { code, node_id, field };
}

// A block is matched to its role by its kind and, for an operation or a rule, by which
// one it runs. The separator cannot occur in a kind or a name.
function matchKey(kind: string, name: string | null | undefined): string {
  return `${kind}\n${name ?? ""}`;
}

export function roleKey(role: TypeRole): string {
  return matchKey(
    role.kind,
    role.kind === "operation" ? role.operation : role.logic_id,
  );
}

export function nodeKey(node: Step): string {
  if (node.kind === "operation") return matchKey("operation", node.operation);
  if (node.kind === "logic") return matchKey("logic", node.logic?.id);
  return matchKey(node.kind, null);
}

type Assigned = {
  roles: Map<string, Step>;
  owners: Map<Step, TypeRole>;
  issues: TypeIssue[];
};

function assigned(
  spec: Workflow,
  definition: CertifiedTypeDefinition,
): Assigned {
  const byKey = new Map(definition.roles.map((role) => [roleKey(role), role]));
  const prefix = definition.code_prefix;
  const roles = new Map<string, Step>();
  const owners = new Map<Step, TypeRole>();
  const issues: TypeIssue[] = [];
  for (const node of spec.nodes) {
    const role = byKey.get(nodeKey(node));
    if (
      node.kind === "subworkflow" ||
      node.kind === "extension" ||
      (node.kind === "logic" && !role)
    )
      issues.push(issue(`${prefix}_block_forbidden`, node.id));
    else if (!role && node.kind === "operation")
      issues.push(issue(`${prefix}_operation_forbidden`, node.id));
    else if (!role) issues.push(issue(`${prefix}_block_forbidden`, node.id));
    else if (roles.has(role.role))
      issues.push(issue(`${prefix}_block_duplicate`, node.id));
    else {
      roles.set(role.role, node);
      owners.set(node, role);
    }
  }
  for (const role of definition.roles)
    if (role.required && !roles.has(role.role))
      issues.push(issue(`${prefix}_block_missing`));
  return { roles, owners, issues };
}

/** The accepted graph with the same optional blocks; failing that, the fullest one. */
function matchingVariant(
  definition: CertifiedTypeDefinition,
  roles: ReadonlyMap<string, Step>,
): [Workflow, boolean] {
  const optional = new Set(
    definition.roles.filter((role) => !role.required).map((role) => role.node),
  );
  const present = new Set(
    definition.roles
      .filter((role) => roles.has(role.role) && optional.has(role.node))
      .map((role) => role.node),
  );
  for (const variant of definition.variants) {
    const has = variant.nodes.filter((node) => optional.has(node.id));
    if (
      new Set(has.map((node) => node.id)).size === present.size &&
      has.every((node) => present.has(node.id))
    )
      return [variant, true];
  }
  let fullest = definition.variants[0];
  for (const variant of definition.variants)
    if (variant.nodes.length > fullest.nodes.length) fullest = variant;
  return [fullest, false];
}

type Names = ReadonlyMap<string, string>;
const renamed = (names: Names, id: string) => names.get(id) ?? id;

/** The part of a block that decides what it reads and does, with sources renamed. */
function settings(node: Step, names: Names): Record<string, unknown> {
  return {
    kind: node.kind,
    operation: node.operation,
    equals: node.equals,
    reviewed: node.review != null,
    pins: [node.logic != null, node.child != null, node.extension != null],
    bindings: Object.fromEntries(
      Object.entries(node.bindings).map(([field, binding]) => [
        field,
        {
          source: renamed(names, binding.source),
          field: binding.field,
          path: binding.path ?? [],
        },
      ]),
    ),
  };
}

/** The exits of a block as sorted text, so two lists are equal when their exits are. */
function exits(spec: Workflow, nodeId: string, names: Names): string[] {
  return spec.edges
    .filter((edge) => edge.source === nodeId)
    .map((edge) => `${edge.port}\n${renamed(names, edge.target)}`)
    .sort();
}

function reaches(spec: Workflow, start: string, goal: string): boolean {
  const seen = new Set<string>();
  const pending = [start];
  while (pending.length) {
    const current = pending.pop()!;
    if (current === goal) return true;
    if (seen.has(current)) continue;
    seen.add(current);
    for (const edge of spec.edges)
      if (edge.source === current) pending.push(edge.target);
  }
  return false;
}

/** Describe a workflow independently of block IDs, order, labels, positions and timing. */
function canonical(
  spec: Workflow,
  definition: CertifiedTypeDefinition,
): Record<string, unknown> {
  const { roles } = assigned(spec, definition);
  const nodes = new Map(definition.roles.map((role) => [role.role, role.node]));
  const names = new Map<string, string>();
  for (const [role, node] of roles) names.set(node.id, nodes.get(role)!);
  const order = (left: string, right: string) =>
    left < right ? -1 : left > right ? 1 : 0;
  return {
    id: definition.workflow_id !== null ? spec.id : null,
    schema_version: spec.schema_version,
    inputs: spec.inputs,
    dependencies: [
      Object.values(spec.logic_definitions ?? {})
        .map((frozen) => frozen.id)
        .sort(),
      Object.keys(spec.child_releases ?? {}).sort(),
      Object.keys(spec.extensions ?? {}).sort(),
    ],
    nodes: spec.nodes
      .map((node): [string, Record<string, unknown>] => [
        renamed(names, node.id),
        settings(node, names),
      ])
      .sort(
        ([left, first], [right, second]) =>
          order(left, right) ||
          order(canonicalJson(first), canonicalJson(second)),
      ),
    edges: spec.edges
      .map(
        (edge) =>
          `${renamed(names, edge.source)}\n${edge.port}\n${renamed(names, edge.target)}`,
      )
      .sort(),
  };
}

/**
 * Return every way a workflow departs from its certified type. An empty result means
 * the graph fits the type; the operations behind its blocks are held to it separately.
 */
export function structure(spec: Workflow, kind: CertifiedType): TypeIssue[] {
  const definition = kind.definition;
  const { roles, owners, issues } = assigned(spec, definition);
  const prefix = definition.code_prefix;
  const byRole = new Map(definition.roles.map((role) => [role.role, role]));
  const [expected, offered] = matchingVariant(definition, roles);
  if (!offered) issues.push(issue(`${prefix}_block_combination`));
  const blueprint = new Map(expected.nodes.map((node) => [node.id, node]));
  const names = new Map<string, string>();
  for (const [role, node] of roles) names.set(node.id, byRole.get(role)!.node);
  const draftRole = definition.roles.find((role) => role.ai_draft);
  const draft = draftRole && roles.get(draftRole.role);
  if (
    !sameValue(spec.inputs, expected.inputs) ||
    spec.schema_version !== expected.schema_version
  )
    issues.push(issue(`${prefix}_inputs`));
  const unchanged: Names = new Map();
  for (const node of spec.nodes) {
    const role = owners.get(node);
    const drafted = draft
      ? Object.entries(node.bindings)
          .filter(([, binding]) => binding.source === draft.id)
          .map(([field]) => field)
      : [];
    for (const field of drafted)
      issues.push(issue("draft_authority", node.id, field));
    const model = role && blueprint.get(role.node);
    if (!model) continue;
    if (
      !drafted.length &&
      !sameValue(settings(node, names), settings(model, unchanged))
    )
      issues.push(issue(`${prefix}_block_settings`, node.id));
    const wanted = exits(expected, model.id, unchanged);
    const actual = exits(spec, node.id, names);
    if (
      actual.length !== wanted.length ||
      actual.some((exit, index) => exit !== wanted[index])
    ) {
      const loops = spec.edges.some(
        (edge) =>
          edge.source === node.id &&
          !wanted.includes(`${edge.port}\n${renamed(names, edge.target)}`) &&
          reaches(spec, edge.target, node.id),
      );
      issues.push(issue(loops ? "cycle" : `${prefix}_connection`, node.id));
    }
  }
  if (
    !issues.length &&
    !sameValue(canonical(spec, definition), canonical(expected, definition))
  )
    issues.push(issue(`${prefix}_structure`));
  return issues;
}

/**
 * Everything a governing type holds against a workflow and the operations it runs.
 * `types` are the definitions known here besides the built-in ones. A workflow that no
 * type governs has no issues of this kind.
 */
export function certifiedIssues(
  spec: Workflow,
  catalog: ReadonlyMap<string, Operation>,
  types: Iterable<CertifiedType> = [],
): TypeIssue[] {
  let kind: CertifiedType | undefined;
  try {
    kind = governingType(spec, types);
  } catch (error) {
    if (!(error instanceof TypeUnavailable)) throw error;
    return [issue("certified_type_unavailable")];
  }
  if (!kind) return [];
  // Only the operations this workflow runs are held to the type's AI policy.
  const used = new Map(
    [...catalog].filter(([id]) =>
      spec.nodes.some((node) => node.operation === id),
    ),
  );
  return [...structure(spec, kind), ...checkParts(kind, used)];
}

/** Name the block whose AI draft the reviewer may see, from the pinned graph alone. */
export function annotationSource(
  spec: Workflow,
  kind: CertifiedType,
): string | undefined {
  const draftRole = kind.definition.roles.find((role) => role.ai_draft);
  const reviews = spec.nodes.filter((node) => node.kind === "review");
  if (!draftRole || reviews.length !== 1) return undefined;
  const before = spec.edges
    .filter((edge) => edge.target === reviews[0].id)
    .map((edge) => edge.source);
  const models = spec.nodes.filter(
    (node) =>
      node.kind === "operation" && node.operation === draftRole.operation,
  );
  return models.length === 1 &&
    before.length === 1 &&
    before[0] === models[0].id
    ? models[0].id
    : undefined;
}

/**
 * Return what an approval of this packet lets a certified workflow save, or undefined
 * when the packet does not fit the pinned review. The save carries what the reviewer saw
 * less the one labelled AI draft. Whether a draft may be present comes from the pinned
 * graph, never from the packet. Every field that is kept carries an origin the shared
 * policy admits as not written by AI.
 */
export function savedFields(
  spec: Workflow,
  kind: CertifiedType,
  fields: Record<string, JsonValue>,
  origins: Record<string, string>,
): Reviewed | undefined {
  const review = spec.nodes.find((node) => node.kind === "review");
  const bound = review?.bindings ?? {};
  const names = Object.keys(fields);
  const draftAllowed = annotationSource(spec, kind) !== undefined;
  if (
    names.length !== Object.keys(origins).length ||
    !names.every((name) => Object.hasOwn(origins, name))
  )
    return undefined;
  const kept: string[] = [];
  for (const name of names) {
    if (Object.hasOwn(bound, name)) {
      if (!trustedOrigins.includes(origins[name])) return undefined;
      kept.push(name);
    } else if (
      !draftAllowed ||
      name !== aiDraftField ||
      origins[name] !== "ai_draft" ||
      typeof fields[name] !== "string"
    )
      return undefined;
  }
  // What is saved is compared by digest, so 1.0 stays 1.0 and 1 stays 1.
  return {
    fields: wireEntries(fields, kept),
    origins: wireEntries(origins, kept),
  };
}
