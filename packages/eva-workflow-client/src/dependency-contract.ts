import { canonicalJson, sha256 } from "./canonical.js";
import {
  governingType,
  savedFields,
  TypeUnavailable,
} from "./certified-types.js";
import type { CertifiedType, Reviewed } from "./certified-types.js";
import { digestPattern } from "./logic-contract.js";
import {
  array,
  boundedText,
  integer,
  logicFieldList,
  matches,
  namePattern,
  object,
  requireValid,
} from "./schema-wire.js";
import type {
  ChildPin,
  FieldSpec,
  FrozenRelease,
  JsonValue,
  LogicFrozen,
  Workflow,
  WorkflowExtension,
} from "./types.js";

export const releaseIdPattern = /^rel_[a-f0-9]{24}$/;
const financeWorkflows = ["finance-acr-business-v1", "finance-acr-demo-v1"];
const financeOperations = [
  "finance.acr.business.assess.v1",
  "finance.acr.business.opa-in-flight.v1",
];

/** Both protected Finance workflows: the original and the demo's pricing review. */
export function isFinanceWorkflow(id: unknown): boolean {
  return typeof id === "string" && financeWorkflows.includes(id);
}

/**
 * What an approval lets a workflow save. A certified workflow saves what the reviewer
 * saw less its one labelled AI draft; whether a draft may be present comes from the
 * pinned graph and the governing type, never from the packet. A workflow that no type
 * governs keeps the exact-packet rule. `types` are the definitions known here besides
 * the built-in ones, such as the one a release carries. Returns undefined when the
 * packet does not fit the pinned review, or the workflow names a type not known here.
 */
export function approvedResult(
  spec: Workflow,
  fields: Record<string, JsonValue>,
  origins: Record<string, string>,
  types: Iterable<CertifiedType> = [],
): Reviewed | undefined {
  let kind: CertifiedType | undefined;
  try {
    kind = governingType(spec, types);
  } catch (error) {
    if (!(error instanceof TypeUnavailable)) throw error;
    return undefined;
  }
  return kind ? savedFields(spec, kind, fields, origins) : { fields, origins };
}

/** Check the optional model evidence on a receipt: who answered, and with what status. */
export function modelReceipt(
  value: unknown,
  origin: unknown,
  payload: Record<string, unknown>,
): void {
  const data = object(value, "status requested_model served_model");
  const name = /^[ -~]{1,120}$/;
  requireValid(
    ["candidate", "refused", "unavailable"].includes(data.status as string) &&
      matches(data.requested_model, name) &&
      matches(data.served_model, name) &&
      origin === "ai_draft" &&
      (data.status === "candidate" || Object.keys(payload).length === 0),
  );
}

export function childPin(value: unknown): ChildPin {
  const data = object(value, "release_id release_digest");
  requireValid(
    matches(data.release_id, releaseIdPattern) &&
      matches(data.release_digest, digestPattern),
  );
  return value as ChildPin;
}

export function prepareExtension(value: unknown): WorkflowExtension {
  const extension = object(
    value,
    "id version label kind inputs outputs permissions dependencies limits effect implementation",
  );
  requireValid(
    matches(extension.id, namePattern) &&
      integer(
        extension,
        "version",
        extension.version,
        1,
        Number.MAX_SAFE_INTEGER,
      ) &&
      boundedText(extension.label, 60, 1),
  );
  array(extension.dependencies, 0);
  const limits = object(extension.limits, "max_steps max_bytes timeout_ms");
  requireValid(
    integer(limits, "max_steps", limits.max_steps, 1, 256) &&
      integer(limits, "max_bytes", limits.max_bytes, 1, 4096) &&
      integer(limits, "timeout_ms", limits.timeout_ms, 1, 1000),
  );
  const inputs = logicFieldList(extension.inputs);
  const outputs = logicFieldList(extension.outputs);
  const fields = [...inputs, ...outputs];
  const permissions = array(extension.permissions, 1);
  if (extension.kind === "wasm_i32") {
    requireValid(
      extension.effect === "pure" &&
        permissions.length === 0 &&
        outputs.length === 1,
    );
    requireValid(
      fields.every(
        (field) =>
          field.type === "integer" &&
          field.required &&
          !field.nullable &&
          field.enum?.every(
            (item) =>
              typeof item === "number" && item >= -(2 ** 31) && item < 2 ** 31,
          ),
      ),
    );
    const implementation = object(
      extension.implementation,
      "module_base64 export_name",
    );
    const source = implementation.module_base64;
    const maxBytes = limits.max_bytes as number;
    requireValid(
      implementation.export_name === "run" &&
        typeof source === "string" &&
        source.length <= 4 * Math.ceil(maxBytes / 3) &&
        matches(
          source,
          /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/,
        ),
    );
    const decoded = atob(source);
    requireValid(
      decoded.length > 0 &&
        decoded.length <= maxBytes &&
        btoa(decoded) === source,
    );
  } else {
    requireValid(
      extension.kind === "synthetic_service" &&
        extension.effect === "write" &&
        permissions.length === 1 &&
        permissions[0] === "synthetic_ledger_write",
    );
    const implementation = object(extension.implementation, "adapter");
    requireValid(implementation.adapter === "synthetic-ledger/1");
    requireValid(
      inputs.length === 1 &&
        inputs[0].name === "value" &&
        outputs.length === 1 &&
        outputs[0].name === "confirmation" &&
        fields.every(
          (field) =>
            field.type === "string" &&
            field.required &&
            !field.nullable &&
            !field.format &&
            !field.enum?.length,
        ),
    );
  }
  return value as WorkflowExtension;
}

// Bound the expanded graph by call sites and check cross-branch identities.
// A repeated digest contributes a hash check wherever its material occurs.
export class Dependencies {
  readonly logic = new Map<string, LogicFrozen>();
  readonly children = new Map<string, FrozenRelease>();
  readonly extensions = new Map<string, WorkflowExtension>();
  private readonly logicIds = new Map<string, string>();
  private readonly extensionIds = new Map<string, string>();
  private readonly checks: { digest: string; material: unknown }[] = [];
  private nodes = 0;

  constructor(private team?: string) {}

  enter(nodes: number, depth: number): void {
    this.nodes += nodes;
    requireValid(depth <= 3 && this.nodes <= 60);
  }

  addLogic(frozen: LogicFrozen): void {
    const { id, version, digest } = frozen;
    const identity = `${id}/${version}`;
    const retained = this.logic.get(digest);
    requireValid(
      !retained || (retained.id === id && retained.version === version),
    );
    this.record(this.logicIds, identity, digest);
    this.logic.set(digest, frozen);
    this.checks.push({ digest, material: frozen.definition });
  }

  addExtension(digest: string, extension: WorkflowExtension): void {
    this.record(
      this.extensionIds,
      `${extension.id}/${extension.version}`,
      digest,
    );
    this.extensions.set(digest, extension);
    this.checks.push({ digest, material: extension });
  }

  addChild(child: FrozenRelease, ancestry: ReadonlySet<string>): void {
    requireValid(
      !ancestry.has(child.id) &&
        !isFinanceWorkflow(child.workflow_id) &&
        financeOperations.every(
          (id) => !Object.hasOwn(child.material.operations, id),
        ),
    );
    const retained = this.children.get(child.id);
    requireValid(!retained || retained.digest === child.digest);
    this.team ??= child.material.team;
    requireValid(this.team === child.material.team);
    this.children.set(child.id, child);
    this.checks.push({ digest: child.digest, material: child.material });
  }

  /** Hold content to the digest its pin claims, checked with the other digests. */
  expect(digest: string, material: unknown): void {
    this.checks.push({ digest, material });
  }

  /** Take over the digest checks of content that was bounded on its own. */
  adopt(other: Dependencies): void {
    this.checks.push(...other.checks);
  }

  async verifyDigests(): Promise<void> {
    for (const { digest, material } of this.checks)
      requireValid((await sha256(material)) === digest);
  }

  private record(
    identities: Map<string, string>,
    identity: string,
    digest: string,
  ): void {
    const retained = identities.get(identity);
    requireValid(retained === undefined || retained === digest);
    identities.set(identity, digest);
  }
}

export function dependencyManifest(dependencies: Dependencies) {
  const ordered = <Value>(map: Map<string, Value>) =>
    [...map].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));

  const logic_digests = Object.fromEntries(
    ordered(dependencies.logic).map(([key, frozen]) => {
      const { id, version, definition } = frozen;
      const { evaluator, language, profile } = definition;
      return [key, { id, version, evaluator, language, profile }];
    }),
  );
  const child_digests = Object.fromEntries(
    ordered(dependencies.children).map(([key, child]) => [key, child.digest]),
  );
  const extension_digests = Object.fromEntries(
    ordered(dependencies.extensions).map(
      ([key, { id, version, kind, effect }]) => [
        key,
        { id, version, kind, effect },
      ],
    ),
  );
  return {
    logic_digests,
    ...(dependencies.children.size ? { child_digests } : {}),
    ...(dependencies.extensions.size ? { extension_digests } : {}),
  };
}

export function projectedFields(fields: ReadonlyMap<string, FieldSpec[]>) {
  const ordered = [...fields.values()].map((items) =>
    logicFieldList(items).sort(({ name: a }, { name: b }) =>
      a < b ? -1 : a > b ? 1 : 0,
    ),
  );
  requireValid(
    ordered.length &&
      ordered.every(
        (schema) =>
          canonicalJson(schema, false) === canonicalJson(ordered[0], false),
      ),
  );
  return ordered[0];
}
