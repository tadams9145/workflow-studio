import type {
  Binding,
  CertifiedTypeDefinition,
  EdgeSpec,
  Issue,
  LogicFrozen,
  Step,
  TypeRole,
  Workflow,
} from "./types";
import { pruneWorkflowPins } from "./custom-logic";

/**
 * The certified variants describe compatible connections and bindings. A draft can also
 * contain unfinished edits. Only the server decides whether it fits its type.
 */

/** A role's label as a person reads it; an AI draft block says it is a draft. */
export function roleLabel(role: Pick<TypeRole, "label" | "ai_draft">): string {
  return role.ai_draft ? `${role.label} (draft)` : role.label;
}

export function optionalRoles(definition: CertifiedTypeDefinition): TypeRole[] {
  return definition.roles.filter((role) => !role.required);
}

/** The accepted graph with exactly these optional roles, if the type has one. */
export function variantFor(
  definition: CertifiedTypeDefinition,
  optional: readonly string[],
): Workflow | undefined {
  const byName = new Map(optionalRoles(definition).map((r) => [r.role, r]));
  const chosen = new Set(optional);
  if (chosen.size !== optional.length) return undefined;
  if (optional.some((name) => !byName.has(name))) return undefined;
  const wanted = new Set([...chosen].map((name) => byName.get(name)!.node));
  const nodes = new Set([...byName.values()].map((role) => role.node));
  return definition.variants.find((variant) => {
    const present = variant.nodes
      .map((node) => node.id)
      .filter((id) => nodes.has(id));
    return (
      present.length === wanted.size && present.every((id) => wanted.has(id))
    );
  });
}

/** The optional roles of the first accepted graph, which a new draft starts with. */
export function startingOptional(definition: CertifiedTypeDefinition): string[] {
  const first = definition.variants[0];
  if (!first) return [];
  const ids = new Set(first.nodes.map((node) => node.id));
  return optionalRoles(definition)
    .filter((role) => ids.has(role.node))
    .map((role) => role.role);
}

/** What a block does, in the terms a role is described by. Matches the server's matching. */
function blockKey(node: Step): string {
  if (node.kind === "operation") return `operation:${node.operation ?? ""}`;
  if (node.kind === "logic") return `logic:${node.logic?.id ?? ""}`;
  return `${node.kind}:`;
}
function roleKey(role: TypeRole): string {
  if (role.kind === "operation") return `operation:${role.operation ?? ""}`;
  if (role.kind === "logic") return `logic:${role.logic_id ?? ""}`;
  return `${role.kind}:`;
}

export interface DraftBlocks {
  /** Each role of the type, with the draft's block for it when there is one. */
  roles: { role: TypeRole; node?: Step }[];
  /** The draft's blocks that are no role of the type, or a second block for one. */
  others: Step[];
}

/** Matches each block of the draft to the role it plays. */
export function draftBlocks(
  definition: CertifiedTypeDefinition,
  spec: Workflow,
): DraftBlocks {
  const byKey = new Map(definition.roles.map((role) => [roleKey(role), role]));
  const taken = new Map<string, Step>();
  const others: Step[] = [];
  for (const node of spec.nodes) {
    const role = byKey.get(blockKey(node));
    if (role && !taken.has(role.role)) taken.set(role.role, node);
    else others.push(node);
  }
  return {
    roles: definition.roles.map((role) => ({
      role,
      node: taken.get(role.role),
    })),
    others,
  };
}

export interface OptionalChange {
  role: TypeRole;
  present: boolean;
  /** True when adding or removing this block gives one of the type's accepted graphs. */
  allowed: boolean;
}

/** For each optional role: whether the draft has it, and whether it may be added or removed. */
export function optionalChanges(
  definition: CertifiedTypeDefinition,
  spec: Workflow,
): OptionalChange[] {
  const blocks = draftBlocks(definition, spec);
  const present = new Set(
    blocks.roles
      .filter((row) => row.node && !row.role.required)
      .map((row) => row.role.role),
  );
  const requiredMissing = blocks.roles.some(
    (row) => row.role.required && !row.node,
  );
  // A draft that fits no accepted graph is repaired by choosing the type again, not here.
  const fits =
    !requiredMissing &&
    blocks.others.length === 0 &&
    !!variantFor(definition, [...present]);
  return optionalRoles(definition).map((role) => {
    const has = present.has(role.role);
    const next = has
      ? [...present].filter((name) => name !== role.role)
      : [...present, role.role];
    return {
      role,
      present: has,
      allowed: fits && !!variantFor(definition, next),
    };
  });
}

/** The keys here are template node IDs. Authors may change every ID in the draft. */
function activeVariant(definition: CertifiedTypeDefinition, spec: Workflow) {
  const blocks = draftBlocks(definition, spec);
  const kept = new Map<string, Step>();
  const optional: string[] = [];
  for (const { role, node } of blocks.roles) {
    if (!node) continue;
    kept.set(role.node, node);
    if (!role.required) optional.push(role.role);
  }
  return { kept, variant: variantFor(definition, optional), others: blocks.others };
}

function sameBinding(a?: Binding, b?: Binding) {
  return a?.source === b?.source && a?.field === b?.field &&
    JSON.stringify(a?.path ?? []) === JSON.stringify(b?.path ?? []);
}

/** Carry edits across variants. Only a binding still at its old default follows a changed
 * default. A removed destination stays empty when the two variants share it. */
function switchBindings(
  previous: Step | undefined,
  before: Step | undefined,
  after: Step,
  id: (name: string) => string,
  gone: Set<string>,
) {
  const bindings = { ...previous?.bindings };
  const defaults = before?.bindings ?? {};
  for (const name of new Set([...Object.keys(defaults), ...Object.keys(after.bindings)])) {
    const old = defaults[name];
    const next = after.bindings[name];
    const current = bindings[name];
    if (previous && !sameBinding(current, old && { ...old, source: id(old.source) })) continue;
    if (next) bindings[name] = { ...next, source: id(next.source) };
    else delete bindings[name];
  }
  return Object.fromEntries(Object.entries(bindings).filter(([, b]) => !gone.has(b.source)));
}

export interface RemovedRole {
  step: Step;
  template?: Step;
  frozen?: LogicFrozen;
}

function freeId(preferred: string, taken: ReadonlySet<string>) {
  let candidate = preferred;
  for (let n = 1; taken.has(candidate); n += 1) {
    const suffix = `-${n}`;
    candidate = preferred.slice(0, 64 - suffix.length) + suffix;
  }
  return candidate;
}

/** Keep the removed roles in the mounted editor only. They never travel with a saved draft. */
export function withOptional(
  definition: CertifiedTypeDefinition,
  spec: Workflow,
  optional: readonly string[],
  removed?: Map<string, RemovedRole>,
): Workflow | null {
  const next = variantFor(definition, optional);
  const { kept, variant, others } = activeVariant(definition, spec);
  if (!variant || !next || others.length) return null;
  const wanted = new Set(next.nodes.map((node) => node.id));
  const gone = new Set<string>();
  const ids = new Map<string, string>();
  const logic = { ...next.logic_definitions, ...spec.logic_definitions };
  for (const [name, node] of kept) {
    ids.set(name, node.id);
    if (!wanted.has(name)) gone.add(node.id);
  }
  const before = new Map(variant.nodes.map((node) => [node.id, node]));
  for (const node of next.nodes) {
    if (kept.has(node.id)) continue;
    const saved = removed?.get(node.id);
    if (saved) {
      kept.set(node.id, saved.step);
      if (saved.template) before.set(node.id, saved.template);
      if (saved.frozen) logic[saved.frozen.digest] = saved.frozen;
    }
    ids.set(node.id, freeId(saved?.step.id ?? node.id, new Set(ids.values())));
  }
  const id = (name: string) => ids.get(name) ?? name;
  const nodes = next.nodes.map((template) => {
    const previous = kept.get(template.id);
    const bindings = switchBindings(previous, before.get(template.id), template, id, gone);
    return { ...(previous ?? template), id: id(template.id), bindings };
  });

  // Replace only the connections that the option changes. Do not repair an unrelated
  // disconnection or drop an extra edge that the server still needs to check.
  const remap = (edge: EdgeSpec) => ({ ...edge, source: id(edge.source), target: id(edge.target) });
  const key = ({ source, port, target }: EdgeSpec) => JSON.stringify([source, port, target]);
  const original = new Set(variant.edges.map(remap).map(key));
  const current = new Set(spec.edges.map(key));
  const edges = next.edges.map(remap).filter((edge) =>
    !original.has(key(edge)) || current.has(key(edge)));
  const included = new Set(edges.map(key));
  for (const edge of spec.edges) {
    if (!gone.has(edge.source) && !gone.has(edge.target) &&
        !original.has(key(edge)) && !included.has(key(edge))) edges.push(edge);
  }
  const result = { ...spec, nodes, edges };
  if (spec.schema_version === 4) {
    result.logic_definitions = logic;
    pruneWorkflowPins(result);
  }
  for (const [name, node] of kept) {
    if (gone.has(node.id)) {
      removed?.set(name, {
        step: node,
        template: before.get(name),
        frozen: node.logic && spec.logic_definitions?.[node.logic.digest],
      });
    } else removed?.delete(name);
  }
  return result;
}

/** The server's problems placed beside the block each names; the rest belong to the workflow. */
export function placeIssues(
  issues: readonly Issue[],
  nodeIds: readonly string[],
): { byNode: Map<string, Issue[]>; general: Issue[] } {
  const shown = new Set(nodeIds);
  const byNode = new Map<string, Issue[]>();
  const general: Issue[] = [];
  for (const issue of issues) {
    const id = issue.node_id;
    if (id && shown.has(id)) byNode.set(id, [...(byNode.get(id) ?? []), issue]);
    else general.push(issue);
  }
  return { byNode, general };
}

/** The server's answer for one exact draft: its problems, or why it could not be checked. */
export type DraftCheck =
  | { spec: Workflow; issues: Issue[] }
  | { spec: Workflow; failed: string };

export type ShownCheck =
  | { state: "checking" }
  | { state: "checked"; issues: Issue[] }
  | { state: "failed"; message: string };

/** What is shown for the draft on screen: an answer only if it was given for this very draft. */
export function shownCheck(check: DraftCheck | null, spec: Workflow): ShownCheck {
  if (!check || check.spec !== spec) return { state: "checking" };
  return "failed" in check
    ? { state: "failed", message: check.failed }
    : { state: "checked", issues: check.issues };
}

/** Whether the builder's fields may be changed: never while an action such as a save is in flight. */
export function builderEditable(canEdit: boolean, busy: boolean): boolean {
  return canEdit && !busy;
}

/** Which typed panels a person sees: each by the right it needs, independently of the others. */
export function typedPanels(rights: {
  canAuthor: boolean;
  canSubmit: boolean;
  canActivate: boolean;
  canManage: boolean;
}): { builder: boolean; request: boolean; release: boolean } {
  return {
    builder: rights.canAuthor,
    request: rights.canSubmit,
    release: rights.canAuthor || rights.canActivate || rights.canManage,
  };
}

// Connecting and removing blocks (BU-01). The analyst may change the graph freely; the server
// accepts only a graph that fits the type, and its refusal is shown on the block it names.

export type ExitPort = EdgeSpec["port"];

/** The ways out of a block, in the order they are offered. A saved result has none. */
export function exitPorts(node: Pick<Step, "kind">): ExitPort[] {
  if (node.kind === "publish") return [];
  if (node.kind === "review") return ["approved"];
  if (node.kind === "condition") return ["yes", "no"];
  return ["next"];
}

/** How a way out reads beside the block it leads to. */
export function portWords(port: ExitPort): string {
  return {
    next: "next",
    approved: "on approval",
    yes: "when yes",
    no: "when no",
  }[port];
}

/** The draft's connections out of one block, in the draft's order. */
export function connectionsFrom(spec: Workflow, nodeId: string): EdgeSpec[] {
  return spec.edges.filter((edge) => edge.source === nodeId);
}

/** The blocks one block may still be connected to by this way out. */
export function connectTargets(
  spec: Workflow,
  nodeId: string,
  port: ExitPort,
): Step[] {
  const taken = new Set(
    spec.edges
      .filter((edge) => edge.source === nodeId && edge.port === port)
      .map((edge) => edge.target),
  );
  return spec.nodes.filter((node) => node.id !== nodeId && !taken.has(node.id));
}

/** The draft with one more connection; the same draft when it already has it. */
export function connect(
  spec: Workflow,
  source: string,
  target: string,
  port: ExitPort,
): Workflow {
  const ids = new Set(spec.nodes.map((node) => node.id));
  if (!ids.has(source) || !ids.has(target) || source === target) return spec;
  if (
    spec.edges.some(
      (edge) =>
        edge.source === source && edge.target === target && edge.port === port,
    )
  )
    return spec;
  return { ...spec, edges: [...spec.edges, { source, target, port }] };
}

/** The draft without one connection. */
export function disconnect(spec: Workflow, edge: EdgeSpec): Workflow {
  return {
    ...spec,
    edges: spec.edges.filter(
      (item) =>
        !(
          item.source === edge.source &&
          item.target === edge.target &&
          item.port === edge.port
        ),
    ),
  };
}

/** The draft without one block and every connection to or from it. */
export function removeBlock(
  spec: Workflow,
  nodeId: string,
  memory?: { role: TypeRole; removed: Map<string, RemovedRole> },
): Workflow {
  const step = spec.nodes.find((node) => node.id === nodeId);
  if (memory && step && blockKey(step) === roleKey(memory.role)) {
    memory.removed.set(memory.role.node, {
      step,
      frozen: step.logic && spec.logic_definitions?.[step.logic.digest],
    });
  }
  const result = {
    ...spec,
    nodes: spec.nodes.filter((node) => node.id !== nodeId),
    edges: spec.edges.filter(
      (edge) => edge.source !== nodeId && edge.target !== nodeId,
    ),
  };
  pruneWorkflowPins(result);
  return result;
}

/** Reopened drafts have no undo history. A dangling ID is evidence of an alias
 * only when the certified destination, field and path agree in both directions. */
function restorationIds(
  variant: Workflow,
  spec: Workflow,
  kept: Map<string, Step>,
  restoring: string,
  removed?: Map<string, RemovedRole>,
) {
  const ids = new Map([...kept].map(([name, node]) => [name, node.id]));
  const taken = new Set(["input", ...spec.nodes.map((node) => node.id)]);
  const missing = variant.nodes.filter((node) => !kept.has(node.id));
  const slots: { role: string; alias: string; node: Step; name: string }[] = [];
  for (const target of variant.nodes) {
    const node = kept.get(target.id);
    if (!node) continue;
    for (const [name, expected] of Object.entries(target.bindings)) {
      const current = node.bindings[name];
      if (
        current &&
        !taken.has(current.source) &&
        sameBinding(current, { ...expected, source: current.source })
      ) {
        slots.push({
          role: expected.source,
          alias: current.source,
          node,
          name,
        });
      }
    }
  }
  // Reserve every remembered ID before choosing a default for any missing role.
  for (const { id } of missing) {
    const saved = removed?.get(id)?.step.id;
    if (saved && !taken.has(saved)) {
      ids.set(id, saved);
      taken.add(saved);
    }
  }
  let reconnect: typeof slots = [];
  for (const { id, kind } of missing) {
    if (ids.has(id)) continue;
    const matches = slots.filter((slot) => slot.role === id);
    const alias = matches[0]?.alias;
    if (
      !alias ||
      taken.has(alias) ||
      matches.some((slot) => slot.alias !== alias) ||
      slots.some((slot) => slot.alias === alias && slot.role !== id)
    )
      continue;
    // Keep the alias reserved for this role even if another missing block is added first.
    taken.add(alias);
    // A rule without its original pin comes from the certified template. Reconnect
    // its consumers when restoring it, without claiming to recover a discarded pin.
    if (kind === "logic" && id === restoring && alias !== id)
      reconnect = matches;
    else ids.set(id, alias);
  }
  for (const { id } of missing) {
    if (ids.has(id)) continue;
    const candidate = freeId(id, taken);
    ids.set(id, candidate);
    taken.add(candidate);
  }
  return { ids, reconnect };
}

/** Restore the block, its settings and the selected variant's own connections.
 * Another role may already be using the template ID. */
export function addRoleBlock(
  definition: CertifiedTypeDefinition,
  spec: Workflow,
  roleName: string,
  removed?: Map<string, RemovedRole>,
): Workflow | null {
  const role = definition.roles.find((item) => item.role === roleName);
  if (!role) return null;
  const { kept, variant } = activeVariant(definition, spec);
  if (kept.has(role.node)) return null;
  if (!role.required) {
    const present = draftBlocks(definition, spec)
      .roles.filter((row) => row.node && !row.role.required)
      .map((row) => row.role.role);
    const fits = optionalChanges(definition, spec).find(
      (item) => item.role.role === roleName,
    )?.allowed;
    if (fits) {
      const next = withOptional(
        definition,
        spec,
        [...present, roleName],
        removed,
      );
      if (next) return next;
    }
  }
  const source = role.required
    ? variant
    : definition.variants.find((item) =>
        item.nodes.some((node) => node.id === role.node),
      );
  const template = source?.nodes.find((node) => node.id === role.node);
  if (!source || !template) return null;
  const { ids, reconnect } = restorationIds(
    source,
    spec,
    kept,
    role.node,
    removed,
  );
  const id = (name: string) => ids.get(name) ?? name;
  const saved = removed?.get(role.node);
  const node = {
    ...(saved?.step ?? template),
    id: id(role.node),
    bindings:
      saved?.step.bindings ??
      switchBindings(undefined, undefined, template, id, new Set()),
  };
  const nodes = spec.nodes.map((target) => {
    const repairs = reconnect.filter((slot) => slot.node === target);
    if (!repairs.length) return target;
    const bindings = { ...target.bindings };
    for (const { name } of repairs)
      bindings[name] = { ...bindings[name], source: node.id };
    return { ...target, bindings };
  });
  let next: Workflow = { ...spec, nodes: [...nodes, node] };
  const frozen =
    saved?.frozen ??
    (node.logic && source.logic_definitions?.[node.logic.digest]);
  if (frozen)
    next.logic_definitions = {
      ...spec.logic_definitions,
      [frozen.digest]: frozen,
    };
  for (const edge of source.edges) {
    if (edge.source === role.node || edge.target === role.node)
      next = connect(next, id(edge.source), id(edge.target), edge.port);
  }
  removed?.delete(role.node);
  return next;
}

/**
 * The server's problems placed beside the block each names, as `placeIssues` does, and a
 * missing block's problem beside the empty row of the role it names, so that a refused
 * removal is shown where the block was.
 */
export function placeRoleIssues(
  issues: readonly Issue[],
  definition: CertifiedTypeDefinition,
  spec: Workflow,
): {
  byNode: Map<string, Issue[]>;
  byMissingRole: Map<string, Issue[]>;
  general: Issue[];
} {
  const placed = placeIssues(
    issues,
    spec.nodes.map((node) => node.id),
  );
  const missing = draftBlocks(definition, spec).roles.filter((row) => !row.node);
  const byMissingRole = new Map<string, Issue[]>();
  const general: Issue[] = [];
  for (const issue of placed.general) {
    const role = issue.code.endsWith("_block_missing")
      ? missing.find((row) =>
          issue.message.includes(`no ${row.role.label} block`),
        )?.role
      : undefined;
    if (role)
      byMissingRole.set(role.role, [
        ...(byMissingRole.get(role.role) ?? []),
        issue,
      ]);
    else general.push(issue);
  }
  return { byNode: placed.byNode, byMissingRole, general };
}

// Which fields a block reads from another block. Like connections, the analyst may change
// them freely and the server refuses what the type does not allow, such as the AI draft's text
// entering the saved result (`draft_authority`).

/** The certified validator compares exact source roles, field names and paths, even
 * for outputs of the same scalar type. Never infer a destination from an output's name. */
export function mappingSlots(
  definition: CertifiedTypeDefinition,
  spec: Workflow,
  nodeId: string,
) {
  const { kept, variant, others } = activeVariant(definition, spec);
  const template = variant?.nodes.find((node) => kept.get(node.id)?.id === nodeId);
  if (!template || others.length) return [];
  return Object.entries(template.bindings).map(([name, binding]) => {
    const id = binding.source === "input" ? "input" : kept.get(binding.source)?.id;
    const source = id ? { ...binding, source: id } : undefined;
    const current = kept.get(template.id)?.bindings[name];
    return { name, source, matches: !!source && sameBinding(current, source) };
  });
}

export function restoreMapping(
  definition: CertifiedTypeDefinition,
  spec: Workflow,
  nodeId: string,
  name: string,
): Workflow {
  const slot = mappingSlots(definition, spec, nodeId).find((item) => item.name === name);
  const source = slot?.source;
  if (!source || slot.matches) return spec;
  return {
    ...spec,
    nodes: spec.nodes.map((item) => item.id !== nodeId ? item :
      { ...item, bindings: { ...item.bindings, [name]: source } }),
  };
}

/** A field one block reads from another block's output. */
export interface ReadField {
  name: string;
  source: string;
  field: string;
}

/** The fields a block reads from other blocks of the draft, in the order the draft has them. */
export function readsFromBlocks(spec: Workflow, node: Step): ReadField[] {
  const ids = new Set(spec.nodes.map((item) => item.id));
  return Object.entries(node.bindings ?? {})
    .filter(([, binding]) => ids.has(binding.source) && binding.source !== node.id)
    .map(([name, binding]) => ({ name, source: binding.source, field: binding.field }));
}

/**
 * The outputs a block may read: each other operation block's outputs, by the operation's
 * fields in the catalog. Blocks whose operation is not in the catalog offer none.
 */
export function readableOutputs(
  spec: Workflow,
  node: Step,
  outputs: ReadonlyMap<string, readonly string[]>,
): { source: string; label: string; field: string }[] {
  return spec.nodes.flatMap((item) =>
    item.id === node.id || item.kind !== "operation" || !item.operation
      ? []
      : (outputs.get(item.operation) ?? []).map((field) => ({
          source: item.id,
          label: item.label || "Unnamed block",
          field,
        })),
  );
}

/**
 * The draft with `node` reading `field` of block `source`, under the field's own name or, when
 * the block already reads a field by that name, under the first free `<source>_<field>` name.
 */
export function readField(
  spec: Workflow,
  nodeId: string,
  source: string,
  field: string,
): Workflow {
  const node = spec.nodes.find((item) => item.id === nodeId);
  if (!node || !spec.nodes.some((item) => item.id === source) || source === nodeId)
    return spec;
  const taken = new Set(Object.keys(node.bindings ?? {}));
  let name = field;
  for (let n = 1; taken.has(name); n += 1)
    name = n === 1 ? `${source}_${field}` : `${source}_${field}_${n}`;
  return {
    ...spec,
    nodes: spec.nodes.map((item) =>
      item.id === nodeId
        ? { ...item, bindings: { ...item.bindings, [name]: { source, field } } }
        : item,
    ),
  };
}

/** The draft with `node` no longer reading the field it reads under `name`. */
export function stopReading(spec: Workflow, nodeId: string, name: string): Workflow {
  const node = spec.nodes.find((item) => item.id === nodeId);
  if (!node || !(name in (node.bindings ?? {}))) return spec;
  return {
    ...spec,
    nodes: spec.nodes.map((item) => {
      if (item.id !== nodeId || !(name in (item.bindings ?? {}))) return item;
      const { [name]: _gone, ...rest } = item.bindings;
      return { ...item, bindings: rest };
    }),
  };
}
