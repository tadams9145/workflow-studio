import {
  Archive,
  BrainCircuit,
  Database,
  FunctionSquare,
  Split,
  SquareCode,
  UserRoundCheck,
  type LucideProps,
} from "lucide-react";

/** One semantic vocabulary for library items, nodes, inspectors and evidence. */
export const workflowCategories = {
  api: { icon: SquareCode, label: "API fixture" },
  data: { icon: Database, label: "Data fixture" },
  model: { icon: BrainCircuit, label: "Scripted AI" },
  logic: { icon: FunctionSquare, label: "Custom logic" },
  condition: { icon: Split, label: "Condition" },
  review: { icon: UserRoundCheck, label: "Human review" },
  publish: { icon: Archive, label: "Saved result" },
};

export type WorkflowIconKind = keyof typeof workflowCategories;

export function WorkflowGlyph({
  kind,
  size = 18,
  className = "",
  ...props
}: LucideProps & { kind: WorkflowIconKind }) {
  const Icon = workflowCategories[kind].icon;
  return (
    <Icon
      {...props}
      size={size}
      strokeWidth={1.75}
      className={`workflow-glyph ${className}`}
      data-workflow-icon={kind}
      aria-hidden="true"
      focusable="false"
    />
  );
}
