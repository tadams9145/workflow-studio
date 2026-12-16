import { draftBlocks } from "./type-builder";
import type { CaseStep } from "./case-path";
import type {
  CertifiedTypeDefinition,
  Step,
  TypeRole,
  Workflow,
} from "./types";
import type { WorkflowType } from "./workflow-types";

/** A selected synthetic result. Comparisons identify the first difference by role,
 * independently of which steps either version actually recorded. */
export interface BuilderTrace {
  workflowId: string;
  revision: number;
  name: string;
  source: "case" | "comparison";
  steps: readonly (CaseStep & { role_id?: string })[];
  firstDifference?: string;
  observed?: Record<string, string | null>;
  actualOutcome?: "approved" | "returned" | null;
  trigger?: HTMLButtonElement;
}

export function pricingPipeline(
  type: Pick<CertifiedTypeDefinition, "id" | "version">,
) {
  return (
    type.id === "pricing-review" && (type.version === 2 || type.version === 3)
  );
}

/** Use only the pack's recorded examples. Edited case inputs are not additional fixtures. */
export function rehearsalChoices(type: WorkflowType) {
  if (!pricingPipeline(type.definition)) return [];
  return type.cases.flatMap((example) => {
    const value = example.form?.request_id;
    return value ? [{ value, label: `${example.name} · ${value}` }] : [];
  });
}

// This condition belongs to the pricing pipeline. It has no editable node or ports
// in the certified variant. The display ID cannot coincide with a legal draft ID.
const flight: TypeRole = {
  role: "in-flight",
  node: "@in-flight",
  label: "Change in flight?",
  detail:
    "The source check looks for an open change on the agreement. An open change recommends return to the preparer. A reviewer still decides.",
  kind: "condition",
  operation: null,
  logic_id: null,
  required: true,
  ai_draft: false,
  connect: "",
  draft_use: "",
};

/** A presentation projection only. Do not introduce edges across a disconnected draft. */
export function displayedSteps(
  definition: CertifiedTypeDefinition,
  spec: Workflow,
) {
  const blocks = draftBlocks(definition, spec);
  const plain = {
    definition,
    drawing: { nodes: spec.nodes, edges: spec.edges },
    rows: blocks.roles,
  };
  if (
    !pricingPipeline(definition) ||
    definition.roles.some((role) => role.role === flight.role)
  )
    return plain;
  const index = blocks.roles.findIndex(
    ({ role }) => role.role === "read-context",
  );
  if (index < 0) return plain;
  const context = blocks.roles[index].node;
  const next = blocks.roles.slice(index + 1).find(({ node }) => node);
  const fixed: Step = {
    id: flight.node,
    label: flight.label,
    kind: "condition",
    operation: null,
    equals: null,
    bindings: {},
    position: context?.position ?? { x: 0, y: 0 },
  };
  const rows = [...blocks.roles];
  rows.splice(index + 1, 0, { role: flight, node: fixed });
  const edges = spec.edges.flatMap((edge) =>
    edge.source === context?.id &&
    edge.target === next?.node?.id &&
    edge.port === "next" &&
    (next.role.role === "extract" || next.role.role === "check")
      ? [
          { ...edge, target: fixed.id },
          { ...edge, source: fixed.id },
        ]
      : [edge],
  );
  return {
    definition: { ...definition, roles: rows.map(({ role }) => role) },
    drawing: { nodes: [...spec.nodes, fixed], edges },
    rows,
  };
}

export type TraceMark = {
  role: string;
  label: string;
  selected: boolean;
  different: boolean;
  ruleVersion?: number;
  status?: string;
};

export function traceWords(mark: TraceMark) {
  const status = mark.status;
  return [
    mark.different && "First difference",
    status && status[0].toUpperCase() + status.slice(1).replaceAll("_", " "),
  ]
    .filter(Boolean)
    .join(" · ");
}

export function traceMarks(
  rows: ReturnType<typeof displayedSteps>["rows"],
  pricing: boolean,
  trace: BuilderTrace | null,
  selected?: string,
) {
  const marks = new Map<string, TraceMark>();
  const byRole = new Map<string, TraceMark>();
  for (const { role, node } of rows) {
    if (!node) continue;
    const mark = {
      role: role.role,
      label: node.label || role.label,
      selected: role.role === (selected ?? trace?.firstDifference),
      different: role.role === trace?.firstDifference,
      ruleVersion: node.logic?.version,
    };
    marks.set(node.id, mark);
    byRole.set(role.role, mark);
  }

  let unmatched = 0;
  for (const step of trace?.steps ?? []) {
    // Pricing's pipeline reports semantic IDs. Generic case runs record actual block IDs.
    const mark =
      step.role_id !== undefined
        ? byRole.get(step.role_id)
        : pricing
          ? byRole.get(step.node_id)
          : marks.get(step.node_id);
    if (mark) mark.status = step.status;
    else unmatched += 1;
  }
  return { marks, byRole, unmatched };
}
