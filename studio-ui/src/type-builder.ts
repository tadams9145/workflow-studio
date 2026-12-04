import type {
  CertifiedTypeDefinition,
  Issue,
  Step,
  TypeRole,
  Workflow,
} from "./types";

/**
 * A typed draft is always one of its type's accepted graphs. The author names the workflow
 * and its blocks and chooses the optional blocks; every other setting comes from the type.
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

/**
 * The draft with exactly these optional roles: the accepted graph for them, keeping the
 * draft's ID, name, description, pin and the names of the blocks it keeps. Null when the
 * type accepts no such set.
 */
export function withOptional(
  definition: CertifiedTypeDefinition,
  spec: Workflow,
  optional: readonly string[],
): Workflow | null {
  const variant = variantFor(definition, optional);
  if (!variant) return null;
  const copy = JSON.parse(JSON.stringify(variant)) as Workflow;
  const named = new Map<string, string>();
  for (const row of draftBlocks(definition, spec).roles)
    if (row.node) named.set(row.role.node, row.node.label);
  copy.nodes = copy.nodes.map((node) =>
    named.has(node.id) ? { ...node, label: named.get(node.id)! } : node,
  );
  return {
    ...copy,
    id: spec.id,
    name: spec.name,
    description: spec.description,
    certified_type: spec.certified_type,
  };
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
