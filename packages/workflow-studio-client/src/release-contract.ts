import {
  canonicalJson,
  parseWireJson,
  sha256,
  wireCopy,
  wireFloat,
} from "./canonical.js";
import {
  aiDraftField,
  builtinTypes,
  certifiedIssues,
  deepFreeze,
  draftOutput,
  nodeKey,
  roleKey,
  sameValue,
} from "./certified-types.js";
import type { CertifiedType } from "./certified-types.js";
import {
  array,
  boundedText,
  checkPayload,
  checkValue,
  fieldList,
  integer,
  invalidRelease,
  matches,
  namePattern,
  object,
  outputPattern,
  requireValid,
  safeLogicField,
  scalar,
} from "./schema-wire.js";
import type { Data } from "./schema-wire.js";
import { StudioRequestError } from "./errors.js";
import {
  digestPattern,
  logicPin,
  prepareFrozenLogic,
} from "./logic-contract.js";
import { logicFieldList } from "./schema-wire.js";
import { Dependencies, releaseIdPattern } from "./dependency-contract.js";
import { storedBundle } from "./stored-form.js";
import { isWireTimestamp, jsonData } from "./wire.js";
import type {
  Binding,
  CertifiedTypeDefinition,
  FieldSpec,
  Operation,
  LogicFrozen,
  FrozenRelease,
  TypePin,
  TypeRole,
  WorkflowBundle,
  Step,
  ValueSchema,
  Workflow,
} from "./types.js";

export type ReleaseContract = {
  schema_version: 1 | 2;
  release: FrozenRelease;
};

export type LogicManifestDigest = Pick<LogicFrozen, "id" | "version"> &
  Pick<LogicFrozen["definition"], "evaluator" | "language" | "profile">;

export type ReleaseManifest = {
  schema_version: 1 | 2;
  logic_digests?: Record<string, LogicManifestDigest>;
  workflow_id: string;
  release_id: string;
  release_digest: string;
  release_version: number;
  operation_digests: Record<string, string>;
  generator_version: string;
};

export {
  matches,
  invalidRelease,
  checkPayload,
  PayloadError,
} from "./schema-wire.js";
export { releaseIdPattern } from "./dependency-contract.js";
const maxReleaseBytes = 5 * 1024 * 1024;
export const maxExtendedReleaseBytes = 8 * 1024 * 1024;
// The built-in model operation keeps its old rule. Any other operation on the model
// connection writes an AI draft and nothing else.
const builtInModelOperation = "model.summary.v1";
const encoder = new TextEncoder();

// JSON.parse preserves number tokens through its reviver but cannot detect duplicate keys.
export function parseReleaseJson(
  source: string,
  maxBytes = maxReleaseBytes,
  maxDepth = 24,
): unknown {
  requireValid(
    typeof source === "string" && encoder.encode(source).length <= maxBytes,
  );
  const token =
    /"(?:[^"\\\u0000-\u001f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"|[-+0-9.eE]+|true|false|null|[{}\[\],:]|[ \t\r\n]+/y;
  let next = "";
  function advance(): void {
    do {
      if (token.lastIndex === source.length) {
        next = "";
        return;
      }
      const match = token.exec(source);
      requireValid(match);
      next = match[0];
    } while (/^[ \t\r\n]/.test(next));
  }
  function take(expected: string): void {
    requireValid(next === expected);
    advance();
  }
  function scan(depth: number): void {
    requireValid(depth <= maxDepth && next);
    if (next === "{") {
      const names = new Set<string>();
      advance();
      if (next !== ("}" as string)) {
        do {
          requireValid(next.startsWith('"'));
          const key = JSON.parse(next) as string;
          requireValid(!names.has(key));
          names.add(key);
          advance();
          take(":");
          scan(depth + 1);
          if (next !== ("," as string)) break;
          advance();
        } while (true);
      }
      take("}");
    } else if (next === "[") {
      advance();
      if (next !== ("]" as string)) {
        do {
          scan(depth + 1);
          if (next !== ("," as string)) break;
          advance();
        } while (true);
      }
      take("]");
    } else {
      requireValid(!"}],:".includes(next));
      advance();
    }
  }
  advance();
  scan(0);
  requireValid(!next);
  return parseWireJson(source);
}

export function parseReleaseDocument(source: string): unknown {
  const data = parseReleaseJson(source, maxExtendedReleaseBytes, 64);
  requireValid(
    object(data).schema_version === 2 ||
      encoder.encode(source).length <= maxReleaseBytes,
  );
  return data;
}

function legacy(fields: FieldSpec[]): boolean {
  return fields.every(
    (field) =>
      field.type !== "object" &&
      field.type !== "array" &&
      !field.nullable &&
      field.required &&
      !field.enum?.length &&
      field.format === null,
  );
}

function operation(value: unknown, key: string): Operation {
  const data = object(
    value,
    "schema_version id label description connection inputs outputs example_input fixture_response fixture_cases",
  );
  requireValid(
    data.id === key &&
      matches(key, namePattern) &&
      boundedText(data.label, 60, 1) &&
      boundedText(data.description, 300) &&
      integer(data, "schema_version", data.schema_version, 1, 2),
  );
  requireValid(
    [
      "snowflake-fixture",
      "azure-function-fixture",
      "scripted-model",
      "synthetic-fixture",
    ].includes(data.connection as string),
  );
  fieldList(data.inputs);
  fieldList(data.outputs, 0, 1);
  const op = data as unknown as Operation;
  requireValid(
    data.connection !== "scripted-model" ||
      key === builtInModelOperation ||
      draftOutput(op) !== undefined,
  );
  checkPayload(op.inputs, data.example_input);
  checkPayload(op.outputs, data.fixture_response);
  const cases = array(data.fixture_cases, 12);
  requireValid(!cases.length || data.connection === "synthetic-fixture");
  if (op.schema_version === 1)
    requireValid(
      legacy([...op.inputs, ...op.outputs]) &&
        data.connection !== "synthetic-fixture",
    );
  const seen = new Set<string>();
  for (const item of cases) {
    const fixture = object(item, "inputs response error");
    checkPayload(op.inputs, fixture.inputs);
    if (fixture.error === null) checkPayload(op.outputs, fixture.response);
    else
      requireValid(
        fixture.response === null &&
          ["fixture_unavailable", "stale_source"].includes(
            fixture.error as string,
          ),
      );
    const identity = canonicalJson(fixture.inputs, false);
    requireValid(!seen.has(identity));
    seen.add(identity);
  }
  return op;
}

function typePin(value: unknown): TypePin {
  const pin = object(value, "id version digest");
  requireValid(
    matches(pin.id, namePattern) &&
      integer(pin, "version", pin.version, 1, Number.MAX_SAFE_INTEGER) &&
      matches(pin.digest, digestPattern),
  );
  return value as TypePin;
}

function workflow(
  value: unknown,
  workflowId: string,
  strictPositions = true,
): Workflow {
  const v4 = object(value).schema_version === 4;
  const data = object(
    value,
    "schema_version id name description inputs example_input nodes edges" +
      (v4 ? " logic_definitions" : ""),
    "certified_type",
  );
  // A workflow with no type leaves the entry out, so it keeps its digests.
  if (Object.hasOwn(data, "certified_type")) typePin(data.certified_type);
  requireValid(
    data.id === workflowId &&
      boundedText(data.name, 80, 1) &&
      boundedText(data.description, 400) &&
      integer(data, "schema_version", data.schema_version, 1, 4),
  );
  fieldList(data.inputs);
  const spec = data as unknown as Workflow;
  checkPayload(spec.inputs, spec.example_input);
  if (spec.schema_version === 1) requireValid(legacy(spec.inputs));
  for (const item of array(spec.nodes, 20, 1)) {
    const node = object(
      item,
      "id kind label operation bindings equals position",
      v4 ? "review logic guideline_operation" : "review",
    );
    requireValid(
      matches(node.id, namePattern) &&
        boundedText(node.label, 60, 1) &&
        [
          "operation",
          "condition",
          "publish",
          "review",
          ...(v4 ? ["logic"] : []),
        ].includes(node.kind as string),
    );
    requireValid(
      node.kind === "operation"
        ? matches(node.operation, namePattern)
        : node.operation === null,
    );
    requireValid(
      node.kind === "condition" ? scalar(node.equals) : node.equals === null,
    );
    const position = object(node.position, "x y");
    for (const [key, coordinate] of Object.entries(position))
      requireValid(
        typeof coordinate === "number" &&
          Math.abs(coordinate) <= 10000 &&
          (!strictPositions ||
            !Number.isInteger(coordinate) ||
            wireFloat(position, key)),
      );
    if (node.kind === "review") {
      requireValid(spec.schema_version >= 3);
      const review = object(
        node.review,
        "expires_after_seconds evidence_max_age_seconds",
      );
      for (const key of Object.keys(review))
        requireValid(integer(review, key, review[key], 60, 86400));
    } else requireValid(node.review === undefined);
    const bindings = Object.entries(object(node.bindings));
    requireValid(bindings.length <= 12);
    if (node.kind === "publish" || node.kind === "review")
      requireValid(bindings.length > 0);
    for (const [key, item] of bindings) {
      if (node.kind === "publish" || node.kind === "review")
        requireValid(matches(key, outputPattern));
      const binding = object(item, "source field path");
      requireValid(
        matches(binding.source, namePattern) &&
          matches(binding.field, namePattern),
      );
      requireValid(
        array(binding.path, spec.schema_version === 1 ? 0 : 4).every((part) =>
          matches(part, namePattern),
        ),
      );
    }
  }
  for (const item of array(spec.edges, 30)) {
    const edge = object(item, "source target port");
    requireValid(
      matches(edge.source, namePattern) &&
        matches(edge.target, namePattern) &&
        ["next", "yes", "no", "approved"].includes(edge.port as string),
    );
  }
  return spec;
}

function fieldMap(fields: FieldSpec[]): Map<string, FieldSpec> {
  return new Map(fields.map((field) => [field.name, field]));
}

function resolve(source: Map<string, FieldSpec>, binding: Binding): FieldSpec {
  let field = source.get(binding.field);
  requireValid(field);
  let required = field.required !== false;
  for (const segment of binding.path ?? []) {
    requireValid(field.type === "object" && !field.nullable);
    field = field.properties?.find((item) => item.name === segment);
    requireValid(field);
    required &&= field.required !== false;
  }
  return { ...field, required };
}

function assignable(source: ValueSchema, target: ValueSchema): boolean {
  if (
    source.type !== target.type ||
    (source.nullable && !target.nullable) ||
    (target.format && target.format !== source.format)
  )
    return false;
  if (
    target.enum?.length &&
    (!source.enum?.length ||
      !source.enum.every((value) => target.enum!.includes(value)))
  )
    return false;
  if (source.type === "array")
    return (
      source.max_items! <= target.max_items! &&
      assignable(source.items!, target.items!)
    );
  if (source.type === "object") {
    const expected = fieldMap(target.properties ?? []);
    const actual = fieldMap(source.properties ?? []);
    return (
      [...actual.keys()].every((key) => expected.has(key)) &&
      [...expected].every(([key, schema]) => {
        const field = actual.get(key);
        return field
          ? (!schema.required || !!field.required) && assignable(field, schema)
          : !schema.required;
      })
    );
  }
  return true;
}

type GraphShape = {
  publishes: Map<string, FieldSpec[]>;
  publishesDraft: boolean;
  review?: Step;
};

export type WorkflowShape = GraphShape & {
  dependencies: Dependencies;
  /** The definition this release carries, as the types known for checking its runs. */
  types: readonly CertifiedType[];
};

type NodeContract = {
  inputs: FieldSpec[];
  outputs: FieldSpec[];
  publishesDraft?: boolean;
};

// A certified type does not carry its operations. Its graphs are checked with
// `operations` undefined: what an unknown operation accepts and returns is left to the
// check that has it, and every other rule stands.
function graph(
  spec: Workflow,
  operations: Map<string, Operation> | undefined,
  contracts: Map<string, NodeContract>,
  roles: readonly TypeRole[] = [],
): GraphShape {
  const nodes = new Map(spec.nodes.map((node) => [node.id, node]));
  requireValid(nodes.size === spec.nodes.length && !nodes.has("input"));
  const parents = new Map(
    spec.nodes.map((node) => [node.id, new Set<string>()]),
  );
  const outgoing = new Map(
    spec.nodes.map((node) => [
      node.id,
      spec.edges.filter((edge) => edge.source === node.id),
    ]),
  );
  for (const edge of spec.edges) {
    requireValid(
      nodes.has(edge.source) &&
        nodes.has(edge.target) &&
        edge.source !== edge.target,
    );
    parents.get(edge.target)!.add(edge.source);
  }
  requireValid(
    [...parents.values()].filter((set) => set.size === 0).length === 1,
  );
  const dominators = new Map<string, Set<string>>();
  const outputs = new Map([["input", fieldMap(spec.inputs)]]);
  const publishes = new Map<string, FieldSpec[]>();
  let publishesDraft = false;
  const reviews = spec.nodes.filter((node) => node.kind === "review");
  requireValid(reviews.length <= 1);
  const review = reviews[0];
  const used = new Set<string>();
  const drafts = new Set<string>();
  const derivedDrafts = new Set<string>();
  while (dominators.size < nodes.size) {
    const node = spec.nodes.find(
      ({ id }) =>
        !dominators.has(id) &&
        [...parents.get(id)!].every((parent) => dominators.has(parent)),
    );
    requireValid(node);
    const before = [...parents.get(node.id)!].map(
      (parent) => new Set([parent, ...dominators.get(parent)!]),
    );
    const requiredSources = new Set(
      before.length
        ? [...before[0]].filter((source) =>
            before.every((set) => set.has(source)),
          )
        : ["input"],
    );
    dominators.set(node.id, requiredSources);
    const edges = outgoing.get(node.id)!;
    const ports = edges
      .map((edge) => edge.port)
      .sort()
      .join(" ");
    const requiredPorts = {
      operation: "next",
      logic: "next",
      condition: "no yes",
      publish: "",
      review: "approved",
    };
    requireValid(ports === requiredPorts[node.kind]);
    const op = node.operation ? operations?.get(node.operation) : undefined;
    const contract = contracts.get(node.id);
    if (node.kind === "operation" && operations) {
      requireValid(op);
      used.add(op.id);
      if (op.connection === "scripted-model") drafts.add(node.id);
    }
    if (contract?.publishesDraft) derivedDrafts.add(node.id);
    if (node.guideline_operation) {
      const role = roles.find((role) => roleKey(role) === nodeKey(node));
      const definition = spec.logic_definitions?.[node.logic!.digest]?.definition;
      requireValid(
        role?.guideline_operation &&
          sameValue(role.guideline_operation, node.guideline_operation) &&
          definition?.evaluator === "workflow-studio.eval/1" &&
          definition.references?.pricing_guidelines?.version === 1,
      );
    }
    const inputs = node.guideline_operation
      ? []
      : contract?.inputs ?? op?.inputs;
    if (inputs)
      requireValid(
        inputs.every(
          (field) =>
            !field.required || Object.hasOwn(node.bindings, field.name),
        ),
      );
    if (node.kind === "condition")
      requireValid(Object.keys(node.bindings).join() === "value");
    if (node.kind === "review")
      requireValid(nodes.get(edges[0].target)?.kind === "publish");
    const result: FieldSpec[] = [];
    for (const [name, binding] of Object.entries(node.bindings)) {
      requireValid(requiredSources.has(binding.source));
      const target = inputs?.find((field) => field.name === name);
      requireValid(!inputs || target);
      if (!operations && nodes.get(binding.source)?.kind === "operation")
        continue;
      requireValid(outputs.has(binding.source));
      const draft = drafts.has(binding.source);
      const derivedDraft = derivedDrafts.has(binding.source);
      if (draft || derivedDraft) {
        requireValid(
          node.kind === "publish" ||
            node.kind === "logic" ||
            (draft && node.kind === "review"),
        );
        if (node.kind === "logic") derivedDrafts.add(node.id);
        if (node.kind === "publish") publishesDraft = true;
      }
      const field = resolve(outputs.get(binding.source)!, binding);
      if (target)
        requireValid(
          (!target.required || field.required) && assignable(field, target),
        );
      if (node.kind === "condition") {
        requireValid(
          field.required &&
            !field.nullable &&
            field.type !== "object" &&
            field.type !== "array",
        );
        checkValue(field, node.equals, wireFloat(node, "equals"));
      }
      result.push({ ...field, name });
    }
    if (node.kind === "publish") {
      if (review)
        requireValid(
          requiredSources.has(review.id) &&
            canonicalJson(node.bindings) === canonicalJson(review.bindings),
        );
      publishes.set(node.id, result);
    }
    if (op) outputs.set(node.id, fieldMap(op.outputs));
    if (contract)
      outputs.set(
        node.id,
        fieldMap(
          node.guideline_operation ? guidelineOutputFields() : contract.outputs,
        ),
      );
    if (node.kind === "condition")
      outputs.set(node.id, fieldMap([{ name: "outcome", type: "string" }]));
  }
  requireValid(
    (!operations || used.size === operations.size) && publishes.size,
  );
  return { publishes, publishesDraft, review };
}

function checkGuidelineOperation(value: unknown): void {
  const operation = object(value, "kind trigger context");
  requireValid(
    operation.kind === "per_line" &&
      operation.trigger === "check" &&
      operation.context === "pricing_line",
  );
}

/** The installed check's graph outputs after evaluating the pricing lines. */
export function guidelineOutputFields(): FieldSpec[] {
  return [
    {
      name: "route",
      type: "string",
      required: true,
      enum: ["standard-review", "senior-review", "return-to-preparer"],
    },
    {
      name: "outcome",
      type: "string",
      required: true,
      enum: [
        "eligible",
        "additional_review",
        "open_change",
        "insufficient",
        "outside_scope",
      ],
    },
    {
      name: "approval_level",
      type: "string",
      required: true,
      enum: ["standard", "senior"],
    },
  ];
}

function typeRole(value: unknown): TypeRole {
  const role = object(
    value,
    "role node label detail kind operation logic_id required ai_draft connect draft_use",
    "guideline_operation",
  );
  if (Object.hasOwn(role, "guideline_operation")) {
    requireValid(role.kind === "logic");
    checkGuidelineOperation(role.guideline_operation);
  }
  const named = (item: unknown) => item === null || matches(item, namePattern);
  requireValid(
    matches(role.role, namePattern) &&
      matches(role.node, namePattern) &&
      boundedText(role.label, 40, 1) &&
      boundedText(role.detail, 200, 1) &&
      boundedText(role.connect, 200, 1) &&
      boundedText(role.draft_use, 200, 1) &&
      ["condition", "operation", "review", "publish", "logic"].includes(
        role.kind as string,
      ) &&
      named(role.operation) &&
      named(role.logic_id) &&
      typeof role.required === "boolean" &&
      typeof role.ai_draft === "boolean",
  );
  // An operation role names its operation and a rule role its rule; no other role does.
  // Only an operation can write an AI draft. The review and the saved result are required.
  requireValid(
    (role.kind === "operation") === (role.operation !== null) &&
      (role.kind === "logic") === (role.logic_id !== null) &&
      (!role.ai_draft || role.kind === "operation") &&
      (role.required || (role.kind !== "review" && role.kind !== "publish")),
  );
  return value as TypeRole;
}

/**
 * Read a certified type from its stored form and hold it to the policy every type keeps:
 * each accepted graph is a valid workflow in which exactly one review comes before every
 * saved result, the saved result carries exactly what the reviewer saw, and at most one
 * block writes an AI draft, which is the step just before the review and is read by no
 * block. Every entry is written out, so the digest of what is read is the type's pin.
 * `dependencies` takes the digest checks of the rules pinned inside its graphs.
 */
function typeDefinition(
  value: unknown,
  dependencies: Dependencies,
  strictPositions = true,
): CertifiedTypeDefinition {
  const data = object(
    value,
    "schema_version id version label noun description workflow_id code_prefix roles variants",
    "capabilities policy_digest",
  );
  if (Object.hasOwn(data, "capabilities")) {
    const caps = object(
      data.capabilities,
      "schema_version admission_mode scope scope_resolver reviewer result_projection result_digest caller_targets",
    );
    const targets = array(caps.caller_targets, 4, 1);
    requireValid(
      integer(caps, "schema_version", caps.schema_version, 1, 1) &&
        (caps.admission_mode === "pricing" || caps.admission_mode === "generic") &&
        ((caps.scope === null && caps.scope_resolver === null) ||
          (matches(caps.scope, namePattern) && matches(caps.scope_resolver, namePattern))) &&
        matches(caps.reviewer, namePattern) &&
        matches(caps.result_projection, namePattern) &&
        matches(caps.result_digest, digestPattern) &&
        targets.every((target) => matches(target, namePattern)) &&
        new Set(targets).size === targets.length,
    );
  }
  requireValid(
    integer(data, "schema_version", data.schema_version, 1, 1) &&
      matches(data.id, namePattern) &&
      integer(data, "version", data.version, 1, Number.MAX_SAFE_INTEGER) &&
      boundedText(data.label, 40, 1) &&
      boundedText(data.noun, 40, 1) &&
      boundedText(data.description, 400) &&
      (data.workflow_id === null || matches(data.workflow_id, namePattern)) &&
      matches(data.code_prefix, namePattern) &&
      (!Object.hasOwn(data, "policy_digest") || matches(data.policy_digest, digestPattern)),
  );
  const roles = array(data.roles, 12, 2).map(typeRole);
  const variants = array(data.variants, 4, 1).map((item) => {
    const id = object(item).id;
    requireValid(matches(id, namePattern));
    const variant = workflow(item, id, strictPositions);
    // Each graph is bounded as a workflow of its own.
    const pinned = new Dependencies();
    graph(
      variant,
      undefined,
      dependencyNodes(variant, pinned),
      roles,
    );
    dependencies.adopt(pinned);
    return variant;
  });

  const distinct = (values: unknown[]) =>
    new Set(values).size === values.length;
  const count = (test: (role: TypeRole) => boolean) =>
    roles.filter(test).length;
  // Each role has its own name, block ID and kind or operation. A type has exactly one
  // review and one saved result, and at most one AI draft.
  requireValid(
    distinct(roles.map((role) => role.role)) &&
      distinct(roles.map((role) => role.node)) &&
      distinct(roles.map(roleKey)) &&
      count((role) => role.kind === "review") === 1 &&
      count((role) => role.kind === "publish") === 1 &&
      count((role) => role.ai_draft) <= 1,
  );
  const byNode = new Map(roles.map((role) => [role.node, role]));
  const review = roles.find((role) => role.kind === "review")!;
  const draft = roles.find((role) => role.ai_draft);
  const optional = roles
    .filter((role) => !role.required)
    .map((role) => role.node);
  const seen = new Set<string>();
  const optionalSets = new Set<string>();
  for (const variant of variants) {
    const present = variant.nodes.map((node) => node.id);
    requireValid(
      // Every graph uses the reserved workflow ID and has the same request fields.
      (data.workflow_id === null || variant.id === data.workflow_id) &&
        sameValue(variant.inputs, variants[0].inputs) &&
        variant.schema_version === variants[0].schema_version &&
        // A graph contains exactly the type's blocks.
        present.every((id) => byNode.has(id)) &&
        roles.every((role) => !role.required || present.includes(role.node)),
    );
    for (const node of variant.nodes) {
      const role = byNode.get(node.id)!;
      requireValid(
        nodeKey(node) === roleKey(role) &&
          sameValue(node.guideline_operation, role.guideline_operation) &&
          // The AI draft's place in the review packet is reserved.
          (node.kind !== "review" ||
            !Object.hasOwn(node.bindings, aiDraftField)),
      );
      // No operation can declare such a field, whatever the catalog says.
      for (const [name, binding] of Object.entries(node.bindings))
        requireValid(
          [name, binding.field, ...(binding.path ?? [])].every(safeLogicField),
        );
    }
    if (draft && present.includes(draft.node)) {
      const before = variant.edges
        .filter((edge) => edge.target === review.node)
        .map((edge) => edge.source);
      requireValid(
        // The AI draft is the step just before the review, and no block reads it.
        before.length === 1 &&
          before[0] === draft.node &&
          variant.nodes.every((node) =>
            Object.values(node.bindings).every(
              (binding) => binding.source !== draft.node,
            ),
          ),
      );
    }
    for (const id of present) seen.add(id);
    const blocks = optional.filter((id) => present.includes(id)).join("\n");
    // Each graph has a different set of optional blocks.
    requireValid(!optionalSets.has(blocks));
    optionalSets.add(blocks);
  }
  requireValid(
    // Every optional block appears in a graph, and none appears in all of them.
    optional.every(
      (id) =>
        seen.has(id) &&
        !variants.every((variant) =>
          variant.nodes.some((node) => node.id === id),
        ),
    ),
  );
  return value as CertifiedTypeDefinition;
}

/**
 * Read a certified type from its stored form and compute the pin a workflow of that type
 * carries. What is read, checked and kept is a private copy taken before the first wait
 * and frozen all the way down, so nothing its owner does to the object given, then or
 * later, changes what the type accepts.
 */
export async function certifiedType(value: unknown): Promise<CertifiedType> {
  try {
    jsonData(value, 0, 64);
    const dependencies = new Dependencies();
    const definition = typeDefinition(
      deepFreeze(wireCopy(value)),
      dependencies,
    );
    await dependencies.verifyDigests();
    const digest = await sha256(definition);
    return deepFreeze({
      pin: { id: definition.id, version: definition.version, digest },
      definition,
    });
  } catch {
    throw invalidRelease("Invalid certified type.");
  }
}

/**
 * Read the definition carried beside a workflow. A pinned workflow travels with exactly
 * the definition its pin names, and a workflow with no pin with none, not even an empty
 * entry. The pin's digest is that of the definition as written here; it is checked with
 * the other digests.
 */
function carriedType(
  spec: Workflow,
  holder: Data,
  dependencies: Dependencies,
): CertifiedType[] {
  const pin = spec.certified_type;
  requireValid(Object.hasOwn(holder, "certified_type") === (pin !== undefined));
  if (!pin) return [];
  const definition = typeDefinition(holder.certified_type, dependencies);
  requireValid(definition.id === pin.id && definition.version === pin.version);
  dependencies.expect(pin.digest, definition);
  return [{ pin, definition }];
}

const verified = new WeakMap<ReleaseContract, WorkflowShape>();

function freeze(value: unknown): void {
  if (value && typeof value === "object") {
    for (const item of Object.values(value)) freeze(item);
    if (!Object.isFrozen(value)) Object.freeze(value);
  }
}

function releaseRecord(value: unknown): FrozenRelease {
  const release = object(
    value,
    "id workflow_id version digest material created_at",
  );
  const material = object(
    release.material,
    "spec operations team",
    "certified_type",
  );
  requireValid(
    matches(release.id, releaseIdPattern) &&
      matches(release.workflow_id, namePattern) &&
      matches(release.digest, digestPattern) &&
      integer(
        release,
        "version",
        release.version,
        1,
        Number.MAX_SAFE_INTEGER,
      ) &&
      isWireTimestamp(release.created_at) &&
      boundedText(material.team, 128, 1),
  );
  return value as FrozenRelease;
}

function releaseGraph(
  release: FrozenRelease,
  dependencies: Dependencies,
): GraphShape & { types: CertifiedType[] } {
  const spec = workflow(release.material.spec, release.workflow_id);
  const entries = Object.entries(object(release.material.operations));
  requireValid(entries.length <= 20);
  const operations = new Map(
    entries.map(([id, item]) => [id, operation(item, id)]),
  );
  // The governing type is the one carried here, or a built-in one for a reserved ID.
  const types = carriedType(spec, object(release.material), dependencies);
  const shape = graph(
    spec,
    operations,
    dependencyNodes(spec, dependencies),
    types[0]?.definition.roles,
  );
  requireValid(certifiedIssues(spec, operations, types).length === 0);
  return { ...shape, types };
}

function dependencyNodes(
  spec: Workflow,
  dependencies: Dependencies,
): Map<string, NodeContract> {
  const contracts = new Map<string, NodeContract>();
  const nodes = array(spec.nodes, 20, 1);
  dependencies.enter(nodes.length);

  if (spec.schema_version < 4) {
    requireValid(
      nodes.every((value) => {
        const node = object(value);
        return !["logic", "guideline_operation"].some(
          (key) => Object.hasOwn(node, key),
        );
      }),
    );
    return contracts;
  }

  const logic = object(spec.logic_definitions);
  const usedLogic = new Set<string>();

  for (const item of nodes) {
    const node = object(item);
    requireValid(matches(node.id, namePattern));
    requireValid((node.kind === "logic") === Object.hasOwn(node, "logic"));

    if (Object.hasOwn(node, "guideline_operation")) {
      requireValid(
        node.kind === "logic" && Object.keys(object(node.bindings ?? {})).length === 0,
      );
      checkGuidelineOperation(node.guideline_operation);
    }

    if (node.kind === "logic") {
      const pin = logicPin(node.logic);
      const frozen = prepareFrozenLogic(logic[pin.digest]);
      requireValid(
        frozen.id === pin.id &&
          frozen.version === pin.version &&
          frozen.digest === pin.digest,
      );
      if (!usedLogic.has(pin.digest)) dependencies.addLogic(frozen);
      usedLogic.add(pin.digest);
      contracts.set(node.id, {
        inputs: logicFieldList(frozen.definition.inputs),
        outputs: logicFieldList(frozen.definition.output_fields),
      });
    }
  }

  requireValid(usedLogic.size === Object.keys(logic).length);
  return contracts;
}

export function prepareReleaseContract(value: unknown): {
  contract: ReleaseContract;
  shape: WorkflowShape;
} {
  try {
    const v2 =
      Object.getOwnPropertyDescriptor(value ?? {}, "schema_version")?.value ===
      2;
    jsonData(value, 0, v2 ? 64 : 24);
    const envelope = object(value, "schema_version release");
    requireValid(
      integer(envelope, "schema_version", envelope.schema_version, 1, 2),
    );
    requireValid(
      canonicalJson(value).length <=
        (v2 ? maxExtendedReleaseBytes : maxReleaseBytes),
    );
    const release = releaseRecord(envelope.release);
    const dependencies = new Dependencies();
    const graph = releaseGraph(release, dependencies);
    requireValid(v2 === (release.material.spec.schema_version === 4));
    return {
      contract: value as ReleaseContract,
      shape: { ...graph, dependencies },
    };
  } catch {
    throw invalidRelease();
  }
}

export async function verifyReleaseContract(
  contract: ReleaseContract,
  shape: WorkflowShape,
): Promise<ReleaseContract> {
  freeze(contract);
  if ((await sha256(contract.release.material)) !== contract.release.digest)
    throw invalidRelease("Studio release material digest mismatch.");
  await shape.dependencies.verifyDigests();
  verified.set(contract, shape);
  return contract;
}

export async function checkReleaseContract(
  value: unknown,
  releaseId?: string,
): Promise<ReleaseContract> {
  const { contract, shape } = prepareReleaseContract(value);
  if (releaseId !== undefined && contract.release.id !== releaseId)
    throw invalidRelease(
      "The Studio release contract did not match the requested release.",
    );
  return verifyReleaseContract(contract, shape);
}

export function getVerifiedShape(contract: ReleaseContract): WorkflowShape {
  const shape = verified.get(contract);
  requireValid(shape);
  return shape;
}

export async function parseReleaseContract(
  source: string,
): Promise<ReleaseContract> {
  try {
    return await checkReleaseContract(parseReleaseDocument(source));
  } catch (error) {
    if (error instanceof StudioRequestError) throw error;
    throw invalidRelease();
  }
}

// Authoring accepts omitted workflow defaults and server-owned operation
// catalog entries. The embedded dependencies are already immutable.
export async function validateWorkflowPins(spec: Workflow): Promise<void> {
  requireValid(spec.schema_version === 4);
  const dependencies = new Dependencies();
  dependencyNodes(spec, dependencies);
  await dependencies.verifyDigests();
}

// How many lists and objects deep a document goes. An empty one is a level too.
function levels(value: unknown): number {
  if (!value || typeof value !== "object") return 0;
  let deepest = 0;
  for (const item of Object.values(value))
    deepest = Math.max(deepest, levels(item));
  return deepest + 1;
}

async function validateBundle(
  value: unknown,
  workflowId?: string,
): Promise<WorkflowBundle> {
  const v2 =
    Object.getOwnPropertyDescriptor(value ?? {}, "version")?.value === 2;
  // A bundle that names or carries a type is read as the SDK reads it: to 64 levels,
  // counted as the SDK counts, and, at version 1, in the form the SDK stores, in which
  // an ordinary entry that was left out has its default. That form is what its digest
  // covers. A version-1 bundle with no type is read as written, as it always was.
  const typed = namesCertifiedType(value) || hasBundleCases(value);
  jsonData(value, 0, v2 || typed ? 64 : 24);
  if (typed) {
    requireValid(levels(value) <= 64);
    if (!v2) value = storedBundle(value);
  }
  requireValid(
    canonicalJson(value).length <= (v2 ? maxExtendedReleaseBytes : 65536),
  );
  const envelope = object(value, "format version content digest");
  requireValid(
    envelope.format === "workflow-studio.bundle" &&
      integer(envelope, "version", envelope.version, 1, 2) &&
      matches(envelope.digest, digestPattern),
  );
  const content = object(
    envelope.content,
    "workflow operations tests",
    "certified_type cases",
  );
  const workflowData = object(content.workflow);
  requireValid(
    matches(workflowData.id, namePattern) &&
      (workflowData.schema_version === 4) === v2 &&
      (workflowId === undefined || workflowId === workflowData.id),
  );
  const spec = workflow(content.workflow, workflowData.id);
  const operations = new Map<string, Operation>();
  for (const item of array(content.operations, 20)) {
    const data = object(item);
    requireValid(matches(data.id, namePattern) && !operations.has(data.id));
    operations.set(data.id, operation(data, data.id));
  }
  const dependencies = new Dependencies();
  const types = carriedType(spec, content, dependencies);
  graph(
    spec,
    operations,
    dependencyNodes(spec, dependencies),
    types[0]?.definition.roles,
  );
  requireValid(certifiedIssues(spec, operations, types).length === 0);
  const scenarios = new Set<string>();
  for (const item of array(content.tests, 12)) {
    const scenario = object(item, "name inputs status expected_fields reason");
    const expected = object(scenario.expected_fields);
    requireValid(
      matches(scenario.name, namePattern) &&
        !scenarios.has(scenario.name) &&
        canonicalJson(expected).length <= 16000,
    );
    scenarios.add(scenario.name);
    const hasResult = Object.keys(expected).length > 0;
    const validOutcome =
      scenario.status === "blocked"
        ? !hasResult &&
          [
            "fixture_unavailable",
            "stale_source",
            "case_unavailable",
            "customer_unavailable",
          ].includes(scenario.reason as string)
        : scenario.reason === null &&
          (scenario.status === "completed"
            ? hasResult
            : scenario.status === "awaiting_review" && !hasResult);
    requireValid(validOutcome);
    checkPayload(spec.inputs, scenario.inputs);
  }
  if (Object.hasOwn(content, "cases")) {
    requireValid(spec.certified_type !== undefined ||
      builtinTypes().some((kind) => kind.definition.workflow_id === spec.id));
    const names = new Set<string>();
    const cases = array(content.cases, 12);
    requireValid(cases.length >= 3);
    for (const item of cases) {
      const example = object(item, "name form inputs action expected_outcome expected");
      requireValid(
        matches(example.name, namePattern) && !names.has(example.name) &&
        ((example.form === null) !== (example.inputs === null)) &&
        (example.action === "approve" || example.action === "reject") &&
        (example.expected_outcome === "approved" || example.expected_outcome === "returned"),
      );
      names.add(example.name);
      const expected = Object.entries(object(example.expected));
      requireValid(expected.length <= 8 && expected.every(([key, value]) =>
        matches(key, namePattern) && typeof value === "string"));
      if (example.form !== null) {
        const form = Object.entries(object(example.form));
        requireValid(form.length <= 12 && form.every(([key, value]) =>
          matches(key, namePattern) && typeof value === "string"));
      } else {
        checkPayload(spec.inputs, example.inputs);
      }
    }
  }
  await dependencies.verifyDigests();
  requireValid((await sha256(content)) === envelope.digest);
  return value as WorkflowBundle;
}

export async function validateExtendedBundle(
  value: unknown,
  workflowId?: string,
): Promise<WorkflowBundle> {
  requireValid(object(value).version === 2);
  return validateBundle(value, workflowId);
}

// Read an entry of a document that may not have been checked yet, without running
// anything the document brings with it.
function entry(value: unknown, key: string): unknown {
  return value && typeof value === "object"
    ? Object.getOwnPropertyDescriptor(value, key)?.value
    : undefined;
}

export function hasBundleCases(bundle: unknown): boolean {
  const content = entry(bundle, "content");
  return !!content && typeof content === "object" && Object.hasOwn(content, "cases");
}

/** Whether a bundle names or carries a certified type, however the entry is written. */
export function namesCertifiedType(bundle: unknown): boolean {
  const content = entry(bundle, "content");
  const has = (value: unknown) =>
    !!value &&
    typeof value === "object" &&
    Object.hasOwn(value, "certified_type");
  return has(content) || has(entry(content, "workflow"));
}

/**
 * Check a bundle of either version in full. A version-1 bundle with no type is otherwise
 * left to the Studio; one that names or carries a type is held to the type here as well.
 */
export async function validateCertifiedBundle(
  value: unknown,
  workflowId?: string,
): Promise<WorkflowBundle> {
  return validateBundle(value, workflowId);
}

/**
 * Whether a version-1 bundle that names no type fits the built-in type that reserves its
 * workflow ID. Such a workflow belongs to its type by its ID alone, so the bundle has no
 * entry that says so. It is read as the SDK stores it, so one that leaves its defaults
 * out is held to the type all the same. A bundle of any other workflow is not looked at.
 */
export function fitsReservedType(bundle: unknown): boolean {
  const id = entry(entry(entry(bundle, "content"), "workflow"), "id");
  if (!builtinTypes().some((kind) => kind.definition.workflow_id === id))
    return true;
  try {
    const content = object(object(storedBundle(bundle)).content);
    const operations = array(content.operations, 20).map(
      (item) => object(item) as unknown as Operation,
    );
    const issues = certifiedIssues(
      object(content.workflow) as unknown as Workflow,
      new Map(operations.map((item) => [item.id, item])),
    );
    return issues.length === 0;
  } catch {
    return false;
  }
}

export async function parseWorkflowBundle(
  source: string,
): Promise<WorkflowBundle> {
  try {
    const value = parseReleaseJson(source, maxExtendedReleaseBytes, 64);
    requireValid(
      object(value).version === 2 || encoder.encode(source).length <= 65536,
    );
    return await validateBundle(value);
  } catch {
    throw invalidRelease("Invalid Studio workflow bundle.");
  }
}
