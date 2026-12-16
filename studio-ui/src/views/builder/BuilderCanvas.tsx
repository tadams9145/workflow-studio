import { CheckCheck, Braces, PanelRight, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { WorkflowCanvas } from "@/WorkflowCanvas";
import { executionConnectionId } from "@/ConnectionDetails";
import { nodeTypes } from "@/common/WorkflowNode";
import type { WorkspaceState } from "@/useStudioWorkspace";

export function BuilderCanvas({
  busy,
  canAuthor,
  check,
  commitPositions,
  connect,
  draft,
  edges,
  edit,
  inputEditsPending,
  inspectorOpen,
  markStepSelected,
  nodes,
  openInputs,
  selectConnection,
  selectStep,
  selected,
  selectedEdgeId,
  setConnectionSelection,
  setDirty,
  setDraft,
  setError,
  setInspectorOpen,
  setIssues,
  setRelease,
  setUndo,
  spec,
  undo,
  view,
  work,
  workflowInputsTrigger,
}: WorkspaceState["canvas"] & { spec: NonNullable<WorkspaceState["spec"]> }) {
  return (
    <section className="canvas-panel" aria-label="Visual workflow editor">
      <div className="canvas-toolbar">
        <div className="canvas-counts">
          <strong>
            {spec.nodes.length} {spec.nodes.length === 1 ? "step" : "steps"}
          </strong>
          <span aria-hidden="true">·</span>
          <span>
            {spec.edges.length}{" "}
            {spec.edges.length === 1 ? "connection" : "connections"}
          </span>
        </div>
        <div className="canvas-actions">
          <Button
            ref={view === "build" ? workflowInputsTrigger : undefined}
            variant="ghost"
            size="sm"
            disabled={!!busy || !canAuthor}
            onClick={openInputs}
          >
            <Braces size={15} aria-hidden="true" />{" "}
            {inputEditsPending ? "Resume input edits" : "Edit workflow inputs"}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            aria-label="Undo last edit"
            title="Undo last edit"
            disabled={!undo.length || !!busy || !canAuthor}
            onClick={() => {
              const previous = undo.at(-1)!;
              setDraft({ ...draft!, spec: previous });
              setUndo(undo.slice(0, -1));
              if (!previous.nodes.some((n) => n.id === selected))
                markStepSelected(previous.nodes[0]?.id ?? "");
              if (
                selectedEdgeId &&
                !previous.edges.some(
                  (edge) => executionConnectionId(edge) === selectedEdgeId,
                )
              )
                setConnectionSelection(null);
              setError("");
              setDirty(true);
              setRelease(null);
              setIssues([]);
            }}
          >
            <Undo2 size={15} />
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={!!busy || !canAuthor}
            onClick={() => void work("Checking", check)}
          >
            <CheckCheck size={15} /> Check workflow
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-label={
              inspectorOpen ? "Hide step inspector" : "Show step inspector"
            }
            title={
              inspectorOpen ? "Hide step inspector" : "Show step inspector"
            }
            aria-expanded={inspectorOpen}
            aria-controls="step-inspector"
            onClick={() => setInspectorOpen((open) => !open)}
          >
            <PanelRight size={16} aria-hidden="true" />
          </Button>
        </div>
      </div>
      <div className="flow-canvas">
        <WorkflowCanvas
          key={spec.id}
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodeClick={(_, n) => selectStep(n.id)}
          editable={!busy && canAuthor}
          onStepSelect={markStepSelected}
          onPositionsCommit={commitPositions}
          onConnect={connect}
          onEdgeClick={(_, edge) => selectConnection(edge.id)}
          onEdgesChange={(changes) => {
            for (const change of changes) {
              if (change.type !== "select") continue;
              if (change.selected) selectConnection(change.id);
              else {
                setConnectionSelection((current) =>
                  current?.edge === change.id ? null : current,
                );
              }
            }
          }}
          onEdgesDelete={(deleted) =>
            edit((copy) => {
              copy.edges = copy.edges.filter(
                (e) => !deleted.some((d) => d.id === executionConnectionId(e)),
              );
            })
          }
          onNodesDelete={(deleted) => {
            const ids = new Set(deleted.map((n) => n.id));
            if (spec.nodes.every((node) => ids.has(node.id))) {
              setError("Keep at least one step in the workflow.");
              return;
            }
            edit((copy) => {
              copy.nodes = copy.nodes.filter((n) => !ids.has(n.id));
              copy.edges = copy.edges.filter(
                (e) => !ids.has(e.source) && !ids.has(e.target),
              );
            });
          }}
        />
      </div>
    </section>
  );
}
