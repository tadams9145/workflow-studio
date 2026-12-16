import { memo } from "react";
import {
  Handle,
  Position,
  type NodeProps,
  type Node as FlowNode,
} from "@xyflow/react";
import type { Step } from "@/types";
import { BlockCard } from "@/common/BlockCard";
import { ProviderIcon, resolveProvider } from "@/provider-identity";
import {
  WorkflowGlyph,
  workflowCategories as stepCategories,
} from "@/workflow-icons";
import { returnedWords } from "@/decision-words";
export type NodeData = {
  step: Step;
  connection?: string;
  status?: string;
  invalid?: boolean;
  [key: string]: unknown;
};

export function operationCategory(
  connection?: string,
): "api" | "data" | "model" {
  if (connection === "scripted-model") return "model";
  if (connection === "snowflake-fixture") return "data";
  return "api";
}

const WorkflowNode = memo(
  function WorkflowNode({ data, selected }: NodeProps<FlowNode<NodeData>>) {
    const { step, connection, status, invalid } = data;
    const category =
      step.kind === "operation" ? operationCategory(connection) : step.kind;
    const { label } = stepCategories[category];
    const provider =
      step.kind === "operation" ? resolveProvider(connection) : null;
    const inputCount = Object.keys(step.bindings).length;
    return (
      <BlockCard
        category={category}
        icon={
          provider ? (
            <ProviderIcon connection={connection} size={20} />
          ) : (
            <WorkflowGlyph kind={category} size={20} />
          )
        }
        title={step.label}
        caption={provider ? `${provider.service} · ${provider.mode}` : label}
        selected={selected}
        invalid={invalid}
        status={
          status === "completed"
            ? { kind: "completed" }
            : invalid
              ? { kind: "attention" }
              : null
        }
        footer={
          <>
            <code>
              {step.operation ||
                (step.kind === "condition"
                  ? `equals ${String(step.equals ?? "…")}`
                  : step.kind === "review"
                    ? returnedWords.reviewExits
                    : step.kind === "logic"
                      ? `Rule version ${step.logic?.version ?? "—"}`
                      : "Saved result")}
            </code>
            <span>
              {inputCount} {inputCount === 1 ? "input" : "inputs"}
            </span>
          </>
        }
      >
        <Handle type="target" position={Position.Top} />
        {step.kind === "condition" ? (
          <>
            <Handle
              id="yes"
              type="source"
              position={Position.Bottom}
              style={{ left: "28%" }}
            />
            <Handle
              id="no"
              type="source"
              position={Position.Bottom}
              style={{ left: "75%" }}
            />
            <div className="branch-labels">
              <span>Yes</span>
              <span>No</span>
            </div>
          </>
        ) : step.kind !== "publish" ? (
          <Handle
            id={step.kind === "review" ? "approved" : "next"}
            type="source"
            position={Position.Bottom}
          />
        ) : null}
      </BlockCard>
    );
  },
  (previous, next) =>
    previous.data === next.data && previous.selected === next.selected,
);
export const nodeTypes = { workflow: WorkflowNode };
