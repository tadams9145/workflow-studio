import type { Issue, OperationRecord, Step, Workflow } from "./types";

/**
 * Pure helpers for the analyst's pricing-review canvas.
 *
 * Every setting, binding and port comes from the server's blueprint
 * (GET /api/pricing-review/blueprint). Nothing here decides whether a graph is
 * acceptable: the server's validator answers that, and the canvas shows it.
 */
export const PRICING_WORKFLOW_ID = "finance-acr-demo-v1";

export type PricingBlueprint = { workflow: Workflow; cases: unknown[] };
export type PricingRole =
  "condition" | "in_flight" | "rules" | "summary" | "review" | "save";
type Edge = Workflow["edges"][number];
export type Port = Edge["port"];
type Position = Step["position"];

export type PaletteEntry = {
  key: string;
  role: PricingRole | null;
  kind: Step["kind"];
  operation: string | null;
  label: string;
  detail: string;
  optional: boolean;
  available: boolean;
  status: string;
};

const roleOrder: PricingRole[] = [
  "condition",
  "in_flight",
  "rules",
  "summary",
  "review",
  "save",
];
const roleText: Record<PricingRole, { label: string; detail: string }> = {
  condition: {
    label: "Condition",
    detail: "Checks whether a price change is already in flight.",
  },
  in_flight: {
    label: "In-flight check",
    detail: "Holds changes that overlap an open price change.",
  },
  rules: {
    label: "Finance rules",
    detail: "Applies the pricing rules and proposes a route.",
  },
  summary: {
    label: "AI summary (draft)",
    detail: "Optional. Drafts a summary for the reviewer only.",
  },
  review: {
    label: "Review",
    detail: "A reviewer approves or returns the proposal.",
  },
  save: {
    label: "Save result",
    detail: "Saves the approved proposal.",
  },
};
export const portLabels: Record<Port, string> = {
  next: "Next",
  yes: "Yes",
  no: "No",
  approved: "Approved",
};
const PENDING = "Waiting for release owner approval.";
const MISSING = "Not in this workspace's catalog.";
const REGISTERED =
  "Registered in this workspace. A release owner must approve it before it can run.";

const clone = <T>(value: T): T => structuredClone(value);

/** Map each blueprint node to its role by its place in the blueprint graph. */
function blueprintRoles(blueprint: PricingBlueprint): Map<string, PricingRole> {
  const { nodes, edges } = blueprint.workflow;
  const review = nodes.find((n) => n.kind === "review");
  const ruleSource = review
    ? Object.values(review.bindings).find((b) => b.source !== "input")?.source
    : undefined;
  const condition = nodes.find((n) => n.kind === "condition");
  const yes = edges.find((e) => e.source === condition?.id && e.port === "yes");
  const roles = new Map<string, PricingRole>();
  for (const node of nodes) {
    if (node.kind === "condition") roles.set(node.id, "condition");
    else if (node.kind === "review") roles.set(node.id, "review");
    else if (node.kind === "publish") roles.set(node.id, "save");
    else if (node.kind !== "operation") continue;
    else if (node.id === ruleSource) roles.set(node.id, "rules");
    else if (node.id === yes?.target) roles.set(node.id, "in_flight");
    else roles.set(node.id, "summary");
  }
  return roles;
}

function templates(blueprint: PricingBlueprint): Map<PricingRole, Step> {
  const roles = blueprintRoles(blueprint);
  return new Map(
    blueprint.workflow.nodes.flatMap((node) => {
      const role = roles.get(node.id);
      return role ? [[role, node] as const] : [];
    }),
  );
}

export function nodeRole(
  node: Step,
  blueprint: PricingBlueprint,
): PricingRole | null {
  for (const [role, template] of templates(blueprint)) {
    if (
      template.kind === node.kind &&
      (node.kind !== "operation" || template.operation === node.operation)
    )
      return role;
  }
  return null;
}

export function emptyPricingWorkflow(blueprint: PricingBlueprint): Workflow {
  const { schema_version, id, name, description, inputs, example_input } =
    clone(blueprint.workflow);
  return {
    schema_version,
    id,
    name,
    description,
    inputs,
    example_input,
    nodes: [],
    edges: [],
  };
}

export function pricingPalette(
  blueprint: PricingBlueprint,
  catalog: OperationRecord[],
): PaletteEntry[] {
  const known = templates(blueprint);
  const status = new Map(catalog.map((c) => [c.operation.id, c.status]));
  const entries: PaletteEntry[] = roleOrder.flatMap((role) => {
    const template = known.get(role);
    if (!template) return [];
    const state = template.operation
      ? (status.get(template.operation) ?? "missing")
      : "approved";
    return [
      {
        key: role,
        role,
        kind: template.kind,
        operation: template.operation ?? null,
        ...roleText[role],
        optional: role === "summary",
        available: state === "approved",
        status:
          state === "approved" ? "" : state === "missing" ? MISSING : PENDING,
      },
    ];
  });
  const blueprintOps = new Set([...known.values()].map((n) => n.operation));
  for (const record of catalog) {
    if (record.status === "approved" || blueprintOps.has(record.operation.id))
      continue;
    entries.push({
      key: `registered:${record.operation.id}`,
      role: null,
      kind: "operation",
      operation: record.operation.id,
      label: record.operation.label,
      detail: "Your registered operation.",
      optional: false,
      available: true,
      status: REGISTERED,
    });
  }
  return entries;
}

/** Point each non-input binding at the placed block that plays the blueprint source's role. */
function rebind(spec: Workflow, blueprint: PricingBlueprint): Workflow {
  const roles = blueprintRoles(blueprint);
  const known = templates(blueprint);
  const placed = new Map<PricingRole, string>();
  for (const node of spec.nodes) {
    const role = nodeRole(node, blueprint);
    if (role && !placed.has(role)) placed.set(role, node.id);
  }
  return {
    ...spec,
    nodes: spec.nodes.map((node) => {
      const role = nodeRole(node, blueprint);
      const template = role && known.get(role);
      if (!template) return node;
      const bindings = Object.fromEntries(
        Object.entries(template.bindings).map(([key, binding]) => {
          if (binding.source === "input")
            return [key, node.bindings[key] ?? clone(binding)];
          const sourceRole = roles.get(binding.source);
          const source =
            (sourceRole && placed.get(sourceRole)) || binding.source;
          return [key, { ...clone(binding), source }];
        }),
      );
      return { ...node, bindings };
    }),
  };
}

// Room one drawn block needs, with its problems list and a margin, so two never overlap.
const FOOTPRINT = { width: 264, height: 112 };

/** `at`, or the nearest place below it that no placed block already covers. */
function clearPlace(spec: Workflow, at: Position): Position {
  const covered = (place: Position) =>
    spec.nodes.some(
      (n) =>
        Math.abs(n.position.x - place.x) < FOOTPRINT.width &&
        Math.abs(n.position.y - place.y) < FOOTPRINT.height,
    );
  let place: Position = { x: at.x, y: at.y };
  for (let tries = 0; tries <= spec.nodes.length && covered(place); tries += 1)
    place = { x: place.x + 32, y: place.y + FOOTPRINT.height + 8 };
  return place;
}

export function placeBlock(
  spec: Workflow,
  blueprint: PricingBlueprint,
  entry: PaletteEntry,
  id: string,
  position?: Position,
): Workflow {
  const count = spec.nodes.length;
  const template = entry.role ? templates(blueprint).get(entry.role) : null;
  // A block of the pricing review goes where the review draws it, whatever the order it
  // is added in. A registered operation has no drawn place and starts from the grid.
  const at =
    position ??
    clearPlace(
      spec,
      template?.position ?? {
        x: 60 + (count % 4) * 280,
        y: 60 + Math.floor(count / 4) * 220 + (count % 2) * 60,
      },
    );
  const node: Step = template
    ? { ...clone(template), id, position: at }
    : {
        id,
        kind: "operation",
        label: entry.label.slice(0, 60),
        operation: entry.operation,
        bindings: {},
        equals: null,
        position: at,
      };
  return rebind({ ...spec, nodes: [...spec.nodes, node] }, blueprint);
}

export function removeBlock(
  spec: Workflow,
  blueprint: PricingBlueprint,
  id: string,
): Workflow {
  return rebind(
    {
      ...spec,
      nodes: spec.nodes.filter((n) => n.id !== id),
      edges: spec.edges.filter((e) => e.source !== id && e.target !== id),
    },
    blueprint,
  );
}

export function outputPorts(node: Step, blueprint: PricingBlueprint): Port[] {
  const role = nodeRole(node, blueprint);
  const template = role && templates(blueprint).get(role);
  if (!template) return ["next"];
  return [
    ...new Set(
      blueprint.workflow.edges
        .filter((e) => e.source === template.id)
        .map((e) => e.port),
    ),
  ];
}

/** The ways out of a block that lead nowhere yet, in the order the block lists them. */
export function openExits(
  node: Step,
  spec: Workflow,
  blueprint: PricingBlueprint,
): Port[] {
  return outputPorts(node, blueprint).filter(
    (port) =>
      !spec.edges.some((edge) => edge.source === node.id && edge.port === port),
  );
}

/**
 * Places a block and connects one exit of an existing block to it, as one change. It is
 * the same placing and the same connecting as doing the two by hand, so the server
 * judges the result exactly as it would have.
 */
export function addNextBlock(
  spec: Workflow,
  blueprint: PricingBlueprint,
  entry: PaletteEntry,
  id: string,
  source: string,
  port: Port,
): Workflow {
  return connectBlocks(
    placeBlock(spec, blueprint, entry, id),
    blueprint,
    source,
    port,
    id,
  );
}

export function connectBlocks(
  spec: Workflow,
  blueprint: PricingBlueprint,
  source: string,
  port: Port,
  target: string,
): Workflow {
  const from = spec.nodes.find((n) => n.id === source);
  if (!from || !spec.nodes.some((n) => n.id === target))
    throw new Error("Choose two blocks on the canvas to connect.");
  if (!outputPorts(from, blueprint).includes(port))
    throw new Error(
      `${from.label} cannot start a connection from ${portLabels[port] ?? port}.`,
    );
  if (
    spec.edges.some(
      (e) => e.source === source && e.target === target && e.port === port,
    )
  )
    return spec;
  return { ...spec, edges: [...spec.edges, { source, target, port }] };
}

export function disconnectBlocks(spec: Workflow, edge: Edge): Workflow {
  return {
    ...spec,
    edges: spec.edges.filter(
      (e) =>
        !(
          e.source === edge.source &&
          e.target === edge.target &&
          e.port === edge.port
        ),
    ),
  };
}

export function moveBlocks(
  spec: Workflow,
  positions: Record<string, Position>,
): Workflow {
  return {
    ...spec,
    nodes: spec.nodes.map((n) =>
      positions[n.id]
        ? { ...n, position: { x: positions[n.id].x, y: positions[n.id].y } }
        : n,
    ),
  };
}

const humanize = (name: string) =>
  (name.charAt(0).toUpperCase() + name.slice(1)).replaceAll("_", " ");

/** One plain fact about a block, for the line under its name on the canvas. */
export function blockFact(node: Step, role: PricingRole | null): string {
  if (node.kind === "review")
    return `Decision window ${Math.round((node.review?.expires_after_seconds ?? 3600) / 60)} min`;
  if (node.kind === "publish") {
    const count = Object.keys(node.bindings).length;
    return `Saves ${count} ${count === 1 ? "field" : "fields"}`;
  }
  const read = requestFieldsRead(node);
  if (node.kind === "condition")
    return read.length ? `Checks ${read.join(" and ")}` : "Checks the request";
  if (role === null) return "Registered operation";
  if (!read.length) return "Reads earlier results";
  const whole = Object.values(node.bindings).some(
    (binding) => binding.source === "input" && !binding.path?.length,
  );
  return whole
    ? "Reads the request"
    : `Reads ${read.length} request ${read.length === 1 ? "field" : "fields"}`;
}

/** The request fields a block reads, in plain words. Fixed by the blueprint. */
export function requestFieldsRead(node: Step): string[] {
  return Object.values(node.bindings)
    .filter((b) => b.source === "input")
    .map((b) => humanize(b.path?.at(-1) ?? b.field));
}

export type BlockSettings = {
  label?: string;
  /** Review decision window in minutes. */
  expiresMinutes?: number;
};

export function updateBlock(
  spec: Workflow,
  blueprint: PricingBlueprint,
  id: string,
  settings: BlockSettings,
): Workflow {
  const node = spec.nodes.find((n) => n.id === id);
  if (!node) throw new Error("This block is no longer on the canvas.");
  const next: Step = clone(node);
  if (settings.label !== undefined) {
    const label = settings.label.trim();
    if (!label || label.length > 60)
      throw new Error("Enter a block name of 1 to 60 characters.");
    next.label = label;
  }
  // Bindings are the blueprint's: the server refuses any other (pricing_block_settings).
  if (
    Object.keys(settings).some(
      (key) => key !== "label" && key !== "expiresMinutes",
    )
  )
    throw new Error("What a block reads is set by the pricing review.");
  if (settings.expiresMinutes !== undefined) {
    const minutes = settings.expiresMinutes;
    if (
      !next.review ||
      !Number.isInteger(minutes) ||
      minutes < 1 ||
      minutes > 1440
    )
      throw new Error("Enter a decision window of 1 to 1440 minutes.");
    next.review = { ...next.review, expires_after_seconds: minutes * 60 };
  }
  return {
    ...spec,
    nodes: spec.nodes.map((n) => (n.id === id ? next : n)),
  };
}

export function splitIssues(
  issues: Issue[],
  spec: Workflow,
): { byNode: Map<string, Issue[]>; form: Issue[] } {
  const ids = new Set(spec.nodes.map((n) => n.id));
  const byNode = new Map<string, Issue[]>();
  const form: Issue[] = [];
  for (const issue of issues) {
    if (issue.node_id && ids.has(issue.node_id))
      byNode.set(issue.node_id, [...(byNode.get(issue.node_id) ?? []), issue]);
    else form.push(issue);
  }
  return { byNode, form };
}
