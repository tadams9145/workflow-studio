import type {
  CertifiedTypeDefinition,
  EdgeSpec,
  Issue,
  Workflow,
} from "./types";
import { draftBlocks, portWords, roleLabel } from "./type-builder";
import type { WorkflowIconKind } from "./workflow-icons";

/**
 * The read-only picture of a typed draft. It draws what the block list already says: the
 * same blocks in the same order, where the type placed them, joined as the draft joins
 * them. `words` says the same in a sentence per block, for anyone who cannot see it.
 */
export interface PictureBlock {
  id: string;
  position: { x: number; y: number };
  title: string;
  /**
   * The role the block plays in the type. A block still named after its role says
   * instead whether the type requires it, so that it does not give its name twice.
   */
  caption: string;
  icon: WorkflowIconKind;
  /** The exits the draft uses from this block, in the order it lists them. */
  ports: EdgeSpec["port"][];
  problems: string[];
  /** The server accepted the whole draft as it stands. */
  accepted: boolean;
}

export interface TypePicture {
  blocks: PictureBlock[];
  connections: EdgeSpec[];
  words: string;
}

type Drawn = Pick<Workflow, "nodes" | "edges">;

// The distance the types leave between blocks in a row.
const ROW_PITCH = 290;

const icons = {
  condition: "condition",
  operation: "api",
  review: "review",
  publish: "publish",
  logic: "logic",
} as const satisfies Record<string, WorkflowIconKind>;

const plural = (count: number, one: string, many: string) =>
  `${count || "no"} ${count === 1 ? one : many}`;

function sentence(
  label: string,
  exits: readonly EdgeSpec[],
  names: ReadonlyMap<string, string>,
  ends: boolean,
  joined: boolean,
): string {
  if (!exits.length)
    return ends
      ? `${label} ends the workflow.`
      : joined
        ? `${label} goes nowhere yet.`
        : `${label} is not connected to anything.`;
  const targets = exits.map((edge) => {
    const to = names.get(edge.target) ?? "a block that is missing";
    return edge.port === "next"
      ? `to ${to}`
      : `to ${to} ${portWords(edge.port)}`;
  });
  return `${label} goes ${targets.join(" and ")}.`;
}

export function typePicture(
  definition: CertifiedTypeDefinition,
  spec: Drawn,
  problems: ReadonlyMap<string, readonly Issue[]>,
  /** The server has answered for exactly this draft. */
  checked: boolean,
): TypePicture {
  const drafted = draftBlocks(definition, spec as Workflow);
  const ordered = [
    ...drafted.roles.flatMap(({ role, node }) =>
      node ? [{ role, node }] : [],
    ),
    ...drafted.others.map((node) => ({ role: null, node })),
  ];
  const places = new Set(
    ordered.map(({ node }) => `${node.position.x}:${node.position.y}`),
  );
  const stacked = places.size < ordered.length;
  const accepted =
    checked && ordered.every(({ node }) => !problems.get(node.id)?.length);
  const names = new Map(ordered.map(({ node }) => [node.id, node.label]));
  const blocks = ordered.map(({ role, node }, index): PictureBlock => {
    const ports: EdgeSpec["port"][] = [];
    for (const edge of spec.edges)
      if (edge.source === node.id && !ports.includes(edge.port))
        ports.push(edge.port);
    return {
      id: node.id,
      position: stacked ? { x: index * ROW_PITCH, y: 0 } : node.position,
      title: node.label,
      caption: !role
        ? "Not part of this type"
        : roleLabel(role) !== node.label && role.label !== node.label
          ? roleLabel(role)
          : role.required
            ? "Required block"
            : "Optional block",
      icon: role?.ai_draft
        ? "model"
        : (icons[node.kind as keyof typeof icons] ?? "api"),
      ports,
      problems: (problems.get(node.id) ?? []).map((issue) => issue.message),
      accepted,
    };
  });
  if (!blocks.length)
    return { blocks, connections: [], words: "Diagram with no blocks yet." };
  const lines = ordered.map(({ node }) => {
    const exits = spec.edges.filter((edge) => edge.source === node.id);
    const count = problems.get(node.id)?.length ?? 0;
    return (
      sentence(
        node.label,
        exits,
        names,
        node.kind === "publish",
        spec.edges.some((edge) => edge.target === node.id),
      ) +
      (count
        ? ` ${node.label} has ${plural(count, "problem", "problems")}.`
        : "")
    );
  });
  return {
    blocks,
    connections: [...spec.edges],
    words: [
      `Diagram of ${plural(blocks.length, "block", "blocks")} and ${plural(spec.edges.length, "connection", "connections")}.`,
      ...lines,
    ].join(" "),
  };
}
