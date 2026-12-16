import { Plus } from "lucide-react";
import { Fragment, memo, type CSSProperties } from "react";
import {
  Handle,
  Position,
  type Node as FlowNode,
  type NodeProps,
} from "@xyflow/react";
import { BlockCard } from "./common/BlockCard";
import { portLabels, type Port, type PricingRole } from "./pricing-authoring";
import type { Issue, Step } from "./types";
import { WorkflowGlyph, type WorkflowIconKind } from "./workflow-icons";

export type BlockData = {
  step: Step;
  icon: WorkflowIconKind;
  kindLabel: string;
  ports: Port[];
  issues: Issue[];
  /** One plain fact about the block, from its settings. */
  fact: string;
  /** The last check accepted the whole review and nothing has changed since. */
  accepted: boolean;
  /** While an example case's path is drawn: whether the case reached this block. */
  path?: "reached" | "missed" | null;
  /** Exits with nothing connected, and what choosing one of them does; absent when the
      block cannot be added to, such as in a read-only picture. */
  open?: Port[];
  onChooseExit?: (port: Port) => void;
  [key: string]: unknown;
};

export const roleIcon: Record<PricingRole, WorkflowIconKind> = {
  condition: "condition",
  in_flight: "api",
  rules: "api",
  summary: "model",
  review: "review",
  save: "publish",
};

// Handles sit level with the middle of the title row, in rem from the top of the card,
// so connections along a row stay straight whatever the height of each card.
const LEVEL = 2;
const PITCH = 1.25;

/** A block of the pricing review, drawn left to right. */
export const PricingBlock = memo(function PricingBlock({
  data,
  selected,
}: NodeProps<FlowNode<BlockData>>) {
  const { step, icon, kindLabel, ports, issues, fact, accepted, path, open, onChooseExit } =
    data;
  // A way out that means more than "next" is named beside its handle, where it reads
  // before anything is connected and however short the connection is.
  const named = ports.filter((port) => port !== "next");
  const room = Math.max(0, ...named.map((port) => portLabels[port].length));
  return (
    <BlockCard
      className={`pricing-block ${named.length ? "has-exits" : ""}`}
      style={
        named.length
          ? ({ "--exit-room": `${room * 0.4}rem` } as CSSProperties)
          : undefined
      }
      data-block-id={step.id}
      data-path={path ?? undefined}
      category={icon}
      icon={<WorkflowGlyph kind={icon} size={20} />}
      title={step.label}
      caption={kindLabel}
      selected={selected}
      invalid={issues.length > 0}
      status={
        issues.length
          ? { kind: "refused", problems: issues.length }
          : path
            ? { kind: path }
            : accepted
              ? { kind: "accepted" }
              : null
      }
      footer={
        <>
          <span className="node-fact">{fact}</span>
          {icon === "model" && <span className="node-draft">AI draft</span>}
        </>
      }
      problems={issues.map((issue) => issue.message)}
    >
      <Handle
        type="target"
        position={Position.Left}
        style={{ top: `${LEVEL}rem` }}
      />
      {ports.map((port, index) => {
        const top = `${LEVEL + (index - (ports.length - 1) / 2) * PITCH}rem`;
        return (
          <Fragment key={port}>
            <Handle
              id={port}
              type="source"
              position={Position.Right}
              style={{ top }}
            />
            {port !== "next" && (
              <span className="exit-label" style={{ top }}>
                {portLabels[port]}
              </span>
            )}
            {onChooseExit && open?.includes(port) && (
              <button
                type="button"
                className="exit-add nodrag nopan"
                style={{ top }}
                aria-label={`Add a block after ${step.label}${port === "next" ? "" : `, ${portLabels[port]} exit`}`}
                title={`Add a block after ${step.label}${port === "next" ? "" : `, ${portLabels[port]} exit`}`}
                onClick={() => onChooseExit(port)}
              >
                <Plus size={12} aria-hidden="true" />
              </button>
            )}
          </Fragment>
        );
      })}
    </BlockCard>
  );
});
