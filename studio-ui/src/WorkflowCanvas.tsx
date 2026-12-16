import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ReactFlow,
  Background,
  BackgroundVariant,
  Controls,
  useNodesInitialized,
  useReactFlow,
  useStore,
  useStoreApi,
  type Node,
  type NodeChange,
  type ReactFlowProps,
} from "@xyflow/react";
import {
  completedPositions,
  reconcileCanvasNodes,
  updateCanvasNodes,
  type PositionUpdates,
} from "./canvas-state";
import { openingView, revealView } from "./canvas-view";

const fitOptions = { padding: 0.12 };

type Noun = "step" | "block";

/**
 * What a screen reader is told. Delete is switched off on every Studio canvas, so nothing
 * here mentions it, and moving is offered only where the person may edit.
 */
function canvasLabels(noun: Noun, editable: boolean) {
  const select = `Press Enter or Space to select this ${noun}.`;
  const describe = editable
    ? `${select} Then use the arrow keys to move it.`
    : select;
  return {
    "controls.ariaLabel": "Canvas view",
    "controls.zoomIn.ariaLabel": "Zoom in",
    "controls.zoomOut.ariaLabel": "Zoom out",
    "controls.fitView.ariaLabel": "Fit workflow to canvas",
    // The installed library reads the second of these while keyboard support is on and the
    // first while it is off. Both say the same true thing, so neither can mislead.
    "node.a11yDescription.default": describe,
    "node.a11yDescription.keyboardDisabled": describe,
    "node.a11yDescription.ariaLiveMessage": ({
      direction,
    }: {
      direction: string;
    }) => `Moved the selected ${noun} ${direction}.`,
    "edge.a11yDescription.default":
      "Press Enter or Space to select this connection.",
  };
}

const stillMotion = () =>
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

type Props<T extends Node> = Omit<
  ReactFlowProps<T>,
  "onNodesChange" | "nodes"
> & {
  nodes: T[];
  editable: boolean;
  onStepSelect: (id: string) => void;
  onPositionsCommit: (positions: PositionUpdates) => void;
  /** What a node is called on this canvas, in the words a screen reader hears. */
  noun?: Noun;
  /**
   * The smallest zoom the canvas may open at. With it, a workflow too large to read at
   * that size opens at its first block instead of shrinking, adding a block does not
   * refit the view, and a block chosen outside the canvas is brought into view.
   * Without it the whole workflow is fitted whenever its number of steps changes.
   */
  minFitZoom?: number;
};

/** Pointer-rate state stays here; the surrounding workbench only sees completed edits. */
export function WorkflowCanvas<T extends Node>({
  nodes: model,
  editable,
  onStepSelect,
  onPositionsCommit,
  noun = "step",
  minFitZoom,
  ...props
}: Props<T>) {
  const [nodes, setNodes] = useState(model);
  const {
    fitView,
    setViewport,
    getViewport,
    getNodes,
    getNodesBounds,
    getInternalNode,
  } = useReactFlow<T>();
  const store = useStoreApi();
  const narrow = useStore((state) => state.width < 480);
  const measured = useNodesInitialized();
  const labels = useMemo(() => canvasLabels(noun, editable), [noun, editable]);
  const readable = minFitZoom !== undefined;
  const empty = model.length === 0;
  const selectedId = model.find((node) => node.selected)?.id ?? null;
  // The view last opened for: whether the canvas was narrow. Null while there is no view.
  const opened = useRef<boolean | null>(null);
  // The block whose selection began on the canvas, which is already in front of the person.
  const chosenHere = useRef<string | null>(null);

  useLayoutEffect(() => {
    setNodes((current) => reconcileCanvasNodes(model, current));
  }, [model]);

  useEffect(() => {
    if (readable) return;
    const frame = requestAnimationFrame(() => {
      void fitView(fitOptions);
    });
    return () => cancelAnimationFrame(frame);
  }, [readable, fitView, model.length, narrow]);

  // Open once per workflow shown, and again when the canvas crosses the narrow width.
  useEffect(() => {
    if (minFitZoom === undefined) return;
    if (empty) {
      opened.current = null;
      return;
    }
    if (!measured || opened.current === narrow) return;
    const frame = requestAnimationFrame(() => {
      opened.current = narrow;
      const { width, height } = store.getState();
      const view = openingView(
        getNodesBounds(getNodes()),
        { width, height },
        minFitZoom,
        fitOptions.padding,
      );
      if (view) void setViewport(view);
      else void fitView({ ...fitOptions, maxZoom: 1 });
    });
    return () => cancelAnimationFrame(frame);
  }, [
    minFitZoom,
    empty,
    measured,
    narrow,
    store,
    fitView,
    setViewport,
    getNodes,
    getNodesBounds,
  ]);

  // A block chosen from a list, added, or marked by a check may be out of sight.
  useEffect(() => {
    if (!readable || !selectedId || !measured) return;
    if (chosenHere.current === selectedId) return;
    chosenHere.current = null;
    const frame = requestAnimationFrame(() => {
      const node = getInternalNode(selectedId);
      const width = node?.measured.width;
      const height = node?.measured.height;
      if (!node || !width || !height) return;
      const pane = store.getState();
      const next = revealView(
        { ...node.internals.positionAbsolute, width, height },
        getViewport(),
        { width: pane.width, height: pane.height },
      );
      if (next) void setViewport(next, { duration: stillMotion() ? 0 : 180 });
    });
    return () => cancelAnimationFrame(frame);
  }, [
    readable,
    selectedId,
    measured,
    store,
    getInternalNode,
    getViewport,
    setViewport,
  ]);

  const onNodesChange = useCallback(
    (changes: NodeChange<T>[]) => {
      setNodes((current) => updateCanvasNodes(changes, current, editable));
      for (const change of changes) {
        if (change.type === "select" && change.selected) {
          chosenHere.current = change.id;
          onStepSelect(change.id);
        }
      }
      if (editable) {
        const positions = completedPositions(changes);
        if (Object.keys(positions).length) onPositionsCommit(positions);
      }
    },
    [editable, onStepSelect, onPositionsCommit],
  );

  return (
    <ReactFlow
      {...props}
      nodes={nodes}
      onNodesChange={onNodesChange}
      fitView={!readable}
      fitViewOptions={fitOptions}
      defaultMarkerColor="var(--graph-line)"
      minZoom={0.35}
      maxZoom={1.5}
      nodesDraggable={editable}
      nodesConnectable={editable}
      deleteKeyCode={null}
      ariaLabelConfig={labels}
    >
      <Background
        variant={BackgroundVariant.Dots}
        gap={20}
        size={1.2}
        color="var(--canvas-dot)"
      />
      <Controls showInteractive={false} orientation="horizontal" />
    </ReactFlow>
  );
}
