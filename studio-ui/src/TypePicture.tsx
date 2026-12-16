import { useEffect, useId, useMemo, useRef, type RefObject } from "react";
import {
  MarkerType,
  ReactFlow,
  ReactFlowProvider,
  useNodesInitialized,
  useNodesState,
  useReactFlow,
  type Edge as FlowEdge,
  type Node as FlowNode,
} from "@xyflow/react";
import { PricingBlock, type BlockData } from "./PricingBlock";
import type { Issue, Step } from "./types";
import { traceWords, type TraceMark } from "./type-trace";
import type { TypePicture as Picture } from "./type-picture";

const nodeTypes = { block: PricingBlock };

/** Keeps the whole picture in view as it is first drawn and whenever its frame changes size. */
function Fit({
  frame,
  blocks,
}: {
  frame: RefObject<HTMLElement | null>;
  blocks: string;
}) {
  const flow = useReactFlow();
  const ready = useNodesInitialized();
  useEffect(() => {
    const element = frame.current;
    if (!ready || !element) return;
    const fit = () => void flow.fitView({ padding: 0.06, maxZoom: 1 });
    fit();
    const watch = new ResizeObserver(fit);
    watch.observe(element);
    return () => watch.disconnect();
  }, [flow, frame, ready, blocks]);
  return null;
}

/**
 * A picture of a typed draft's blocks and how they connect. It is an illustration of the
 * block list, not a second way to edit: nothing in it takes focus or a pointer, and it
 * reads to a screen reader as one image whose words say what the list says.
 */
export function TypePicture({
  picture,
  steps,
  listId,
  absentLabel,
  marks,
}: {
  marks?: ReadonlyMap<string, TraceMark>;
  picture: Picture;
  /** The draft's blocks, by ID. */
  steps: ReadonlyMap<string, Step>;
  /** The block list this picture illustrates. */
  listId: string;
  absentLabel?: string;
}) {
  const caption = useId();
  const frame = useRef<HTMLDivElement>(null);
  // What is drawn changes only when the picture's content does, whatever else makes the
  // builder render again: the flow measures each block once and keeps that size.
  const content = JSON.stringify([
    picture.blocks,
    picture.connections,
    [...(marks?.entries() ?? [])],
    picture.blocks.map((block) => steps.get(block.id)?.label),
  ]);
  const drawn = useMemo<FlowNode<BlockData>[]>(
    () =>
      picture.blocks.flatMap((block) => {
        const step = steps.get(block.id);
        const mark = marks?.get(block.id);
        return step
          ? [
              {
                id: block.id,
                type: "block",
                className: [
                  mark?.selected && "trace-selected",
                  mark?.different && "trace-difference",
                  mark?.status === "completed" && "trace-completed",
                  mark?.status === "blocked" && "trace-blocked",
                ]
                  .filter(Boolean)
                  .join(" "),
                position: block.position,
                data: {
                  step,
                  icon: block.icon,
                  kindLabel:
                    block.id === "@in-flight" ? "Fixed check" : block.caption,
                  ports: block.ports,
                  issues: block.problems.map(
                    (message) => ({ message }) as Issue,
                  ),
                  fact: mark ? traceWords(mark) : "",
                  accepted:
                    block.id !== "@in-flight" &&
                    block.accepted &&
                    !mark?.status,
                },
              },
            ]
          : [];
      }),
    [content],
  );
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode<BlockData>>(
    [],
  );
  useEffect(() => {
    setNodes((held) =>
      drawn.map((node) => {
        const before = held.find((item) => item.id === node.id);
        return before ? { ...before, ...node } : node;
      }),
    );
  }, [drawn, setNodes]);
  const edges = useMemo<FlowEdge[]>(
    () =>
      picture.connections.map((edge) => ({
        id: `${edge.source}:${edge.port}:${edge.target}`,
        source: edge.source,
        sourceHandle: edge.port,
        target: edge.target,
        type: "default",
        markerEnd: { type: MarkerType.ArrowClosed, color: "var(--graph-line)" },
      })),
    [content],
  );
  if (!picture.blocks.length) return null;
  const description = [...(marks?.values() ?? [])].flatMap((mark) => [
    ...(traceWords(mark) ? [`${mark.label} · ${traceWords(mark)}.`] : []),
    ...(mark.selected ? [`Highlighted step · ${mark.label}.`] : []),
  ]);
  return (
    <figure className="type-picture" aria-labelledby={caption}>
      <div
        role="img"
        aria-label={[
          picture.words.replaceAll("?. ", "? "),
          ...description,
        ].join(" ")}
        aria-details={listId}
      >
        {/* Inert keeps the drawing out of the tab order and away from the pointer.
            aria-hidden says the same to assistive technology that does not read inert. */}
        <div ref={frame} className="type-picture-flow" inert aria-hidden="true">
          <ReactFlowProvider>
            <ReactFlow
              nodes={nodes}
              edges={edges}
              onNodesChange={onNodesChange}
              nodeTypes={nodeTypes}
              minZoom={0.2}
              maxZoom={1}
              nodesDraggable={false}
              nodesConnectable={false}
              nodesFocusable={false}
              edgesFocusable={false}
              elementsSelectable={false}
              panOnDrag={false}
              panOnScroll={false}
              zoomOnScroll={false}
              zoomOnPinch={false}
              zoomOnDoubleClick={false}
              preventScrolling={false}
            >
              <Fit frame={frame} blocks={content} />
            </ReactFlow>
          </ReactFlowProvider>
        </div>
      </div>
      <figcaption id={caption}>
        {absentLabel && (
          <strong>First differing step · {absentLabel} is absent from this draft. </strong>
        )}
        How the blocks connect. The list below has the same blocks and
        connections, and is where they are changed.
      </figcaption>
    </figure>
  );
}
