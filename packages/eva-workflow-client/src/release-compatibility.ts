import { dependencyManifest } from "./dependency-contract.js";
import { canonicalJson, sha256, wireFloat } from "./canonical.js";
import {
  getVerifiedShape,
  invalidRelease,
  matches,
  parseReleaseContract,
  parseReleaseJson,
} from "./release-contract.js";
import type { ReleaseContract, ReleaseManifest } from "./release-contract.js";
import type { FieldSpec, ValueSchema } from "./types.js";
import { jsonData } from "./wire.js";

export type ReleaseCompatibilityStatus =
  "compatible" | "breaking" | "review_required";
export type ReleaseCompatibilityChange = {
  kind: Exclude<ReleaseCompatibilityStatus, "compatible">;
  code: string;
  path: string;
  remediation: string;
};
export type ReleaseCompatibilityReport = {
  schema_version: 1;
  status: ReleaseCompatibilityStatus;
  changes: ReleaseCompatibilityChange[];
};
export type ReleaseLockOptions = { generatorVersion?: string };

type ContractSource = ReleaseContract | string;
type Change = (code: string, path: string) => void;
type Direction = "input" | "output";
const breakingRemediation =
  "Keep the pinned release or update and test the consumer before adopting this release.";
const reviewRemediation =
  "Review the behavior and rehearse the affected paths before adopting this release.";
const stableVersion =
  /^(0|[1-9][0-9]{0,9})\.(0|[1-9][0-9]{0,9})\.(0|[1-9][0-9]{0,9})$/;
const manifestKeys = [
  "schema_version",
  "workflow_id",
  "release_id",
  "release_digest",
  "release_version",
  "operation_digests",
  "generator_version",
] as const;

async function verifiedContract(
  source: ContractSource,
): Promise<ReleaseContract> {
  if (typeof source === "string") return parseReleaseContract(source);
  getVerifiedShape(source);
  return source;
}

function schemaFields(fields: readonly FieldSpec[]): Map<string, FieldSpec> {
  return new Map(fields.map((field) => [field.name, field]));
}

function compareFields(
  before: readonly FieldSpec[],
  after: readonly FieldSpec[],
  direction: Direction,
  path: string,
  breaking: Change,
): void {
  const left = schemaFields(before);
  const right = schemaFields(after);
  for (const [name, oldField] of left) {
    const fieldPath = `${path}/${name}`;
    const newField = right.get(name);
    if (!newField) {
      breaking("field_removed", fieldPath);
      continue;
    }
    const source = direction === "input" ? oldField : newField;
    const target = direction === "input" ? newField : oldField;
    if (source.required === false && target.required !== false)
      breaking("field_presence_changed", fieldPath);
    compareSchema(oldField, newField, direction, fieldPath, breaking);
  }
  for (const [name, field] of right) {
    if (!left.has(name) && (direction === "output" || field.required !== false))
      breaking("field_added", `${path}/${name}`);
  }
}

function compareSchema(
  before: ValueSchema,
  after: ValueSchema,
  direction: Direction,
  path: string,
  breaking: Change,
): void {
  const source = direction === "input" ? before : after;
  const target = direction === "input" ? after : before;
  if (
    source.type !== target.type &&
    !(source.type === "integer" && target.type === "number")
  )
    breaking("type_changed", path);
  if (source.nullable && !target.nullable)
    breaking("nullability_changed", path);
  if (target.format && source.format !== target.format)
    breaking("format_changed", path);
  if (
    target.enum?.length &&
    (!source.enum?.length ||
      !source.enum.every((item) => target.enum!.includes(item)))
  )
    breaking("enum_changed", path);
  if (source.type === "array" && target.type === "array") {
    if ((source.max_items ?? 50) > (target.max_items ?? 50))
      breaking("array_limit_changed", path);
    compareSchema(
      before.items!,
      after.items!,
      direction,
      `${path}/items`,
      breaking,
    );
  }
  if (source.type === "object" && target.type === "object")
    compareFields(
      before.properties ?? [],
      after.properties ?? [],
      direction,
      `${path}/properties`,
      breaking,
    );
}

function compareEntries<T>(
  before: Map<string, T>,
  after: Map<string, T>,
  compare: (key: string, left?: T, right?: T) => void,
): void {
  for (const key of new Set([...before.keys(), ...after.keys()]))
    compare(key, before.get(key), after.get(key));
}

function changed(
  left: unknown,
  right: unknown,
  preserveFloats = false,
): boolean {
  if (left === undefined || right === undefined) return left !== right;
  return (
    canonicalJson(left, preserveFloats) !== canonicalJson(right, preserveFloats)
  );
}

function compareBehavior(
  before: ReleaseContract,
  after: ReleaseContract,
  review: Change,
): void {
  const left = before.release.material;
  const right = after.release.material;
  // The type decides which checks a release passed and whether an approval saves the
  // reviewed packet exactly or less its AI draft. The wire shapes stay the same.
  if (changed(left.spec.certified_type, right.spec.certified_type))
    review("certified_type_changed", "/workflow/certified_type");
  compareEntries(
    new Map(left.spec.nodes.map((node) => [node.id, node])),
    new Map(right.spec.nodes.map((node) => [node.id, node])),
    (id, oldNode, newNode) => {
      const path = `/workflow/nodes/${id}`;
      if (!oldNode || !newNode || oldNode.kind !== newNode.kind)
        review("step_changed", path);
      if (!oldNode || !newNode) return;
      if (changed(oldNode.logic, newNode.logic))
        review("logic_changed", `${path}/logic`);
      if (changed(oldNode.child, newNode.child))
        review("child_changed", `${path}/child`);
      if (changed(oldNode.extension, newNode.extension))
        review("extension_changed", `${path}/extension`);
      if (oldNode.operation !== newNode.operation)
        review("operation_changed", `${path}/operation`);
      if (changed(oldNode.equals, newNode.equals))
        review("condition_changed", `${path}/equals`);
      if (changed(oldNode.review, newNode.review))
        review("review_policy_changed", `${path}/review`);
      compareEntries(
        new Map(Object.entries(oldNode.bindings)),
        new Map(Object.entries(newNode.bindings)),
        (field, oldBinding, newBinding) => {
          if (changed(oldBinding, newBinding))
            review("mapping_changed", `${path}/bindings/${field}`);
        },
      );
    },
  );
  const routes = (
    edges: ReleaseContract["release"]["material"]["spec"]["edges"],
  ) =>
    new Map(edges.map((edge) => [`${edge.source}/${edge.port}`, edge.target]));
  compareEntries(
    routes(left.spec.edges),
    routes(right.spec.edges),
    (route, oldTarget, newTarget) => {
      if (oldTarget !== newTarget)
        review("route_changed", `/workflow/edges/${route}`);
    },
  );
  compareEntries(
    new Map(Object.entries(left.operations)),
    new Map(Object.entries(right.operations)),
    (id, oldOperation, newOperation) => {
      if (changed(oldOperation, newOperation, true))
        review("operation_content_changed", `/operations/${id}`);
    },
  );
}

export async function compareReleases(
  before: ContractSource,
  after: ContractSource,
): Promise<ReleaseCompatibilityReport> {
  const [left, right] = await Promise.all([
    verifiedContract(before),
    verifiedContract(after),
  ]);
  const changes: ReleaseCompatibilityChange[] = [];
  const breaking: Change = (code, path) =>
    changes.push({
      kind: "breaking",
      code,
      path,
      remediation: breakingRemediation,
    });
  const review: Change = (code, path) =>
    changes.push({
      kind: "review_required",
      code,
      path,
      remediation: reviewRemediation,
    });
  if (left.release.workflow_id !== right.release.workflow_id)
    breaking("workflow_identity_changed", "/workflow/id");
  if (left.release.material.team !== right.release.material.team)
    breaking("workspace_changed", "/workspace");
  if (!changes.length) {
    compareFields(
      left.release.material.spec.inputs,
      right.release.material.spec.inputs,
      "input",
      "/workflow/inputs",
      breaking,
    );
    compareEntries(
      getVerifiedShape(left).publishes,
      getVerifiedShape(right).publishes,
      (node, oldFields, newFields) => {
        const path = `/published/${node}`;
        if (!oldFields) breaking("branch_added", path);
        else if (!newFields) breaking("branch_removed", path);
        else
          compareFields(
            oldFields,
            newFields,
            "output",
            `${path}/fields`,
            breaking,
          );
      },
    );
    compareBehavior(left, right, review);
  }
  const order = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
  changes.sort(
    (a, b) =>
      order(a.kind, b.kind) || order(a.path, b.path) || order(a.code, b.code),
  );
  const status = changes.some((item) => item.kind === "breaking")
    ? "breaking"
    : changes.length
      ? "review_required"
      : "compatible";
  return { schema_version: 1, status, changes };
}

export async function validateReleaseLock(
  lock: unknown,
  source: ContractSource,
  { generatorVersion }: ReleaseLockOptions = {},
): Promise<ReleaseManifest> {
  const invalid = () =>
    invalidRelease("The consumer lock did not match the pinned release.");
  const contract = await verifiedContract(source);
  const v2 = contract.schema_version === 2;
  const maximum = v2 ? 256 * 1024 : 4096;
  const dependencies = v2
    ? dependencyManifest(getVerifiedShape(contract).dependencies)
    : {};
  const keys = [...manifestKeys, ...Object.keys(dependencies)];
  let value: unknown;
  try {
    value = typeof lock === "string" ? parseReleaseJson(lock, maximum) : lock;
    jsonData(value);
    if (canonicalJson(value).length > maximum) throw invalid();
  } catch {
    throw invalid();
  }
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw invalid();
  const manifest = value as ReleaseManifest;
  if (
    Object.keys(manifest).length !== keys.length ||
    !keys.every((key) => Object.hasOwn(manifest, key)) ||
    manifest.schema_version !== contract.schema_version ||
    wireFloat(manifest, "schema_version") ||
    wireFloat(manifest, "release_version") ||
    !matches(manifest.generator_version, stableVersion) ||
    (generatorVersion !== undefined &&
      manifest.generator_version !== generatorVersion) ||
    !manifest.operation_digests ||
    typeof manifest.operation_digests !== "object" ||
    Array.isArray(manifest.operation_digests)
  )
    throw invalid();

  const {
    generator_version,
    workflow_id,
    release_id,
    release_digest,
    release_version,
  } = manifest;
  const operationDigests = new Map(Object.entries(manifest.operation_digests));
  const { release } = contract;
  if (
    workflow_id !== release.workflow_id ||
    release_id !== release.id ||
    release_digest !== release.digest ||
    release_version !== release.version
  )
    throw invalid();
  const operations = Object.entries(release.material.operations);
  if (operationDigests.size !== operations.length) throw invalid();
  const expected = await Promise.all(
    operations.map(
      async ([id, operation]) => [id, await sha256(operation)] as const,
    ),
  );
  if (expected.some(([id, digest]) => operationDigests.get(id) !== digest))
    throw invalid();
  for (const [key, expected] of Object.entries(dependencies)) {
    if (
      canonicalJson((manifest as unknown as Record<string, unknown>)[key]) !==
      canonicalJson(expected)
    )
      throw invalid();
  }
  return {
    schema_version: contract.schema_version,
    ...dependencies,
    workflow_id,
    release_id,
    release_digest,
    release_version,
    operation_digests: Object.fromEntries(
      expected.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)),
    ),
    generator_version,
  };
}
