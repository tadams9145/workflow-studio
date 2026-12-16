import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  MarkerType,
  ReactFlowProvider,
  type Connection,
  type Edge as FlowEdge,
  type Node as FlowNode,
} from "@xyflow/react";
import {
  CircleCheck,
  CircleHelp,
  OctagonAlert,
  Redo2,
  Undo2,
} from "lucide-react";
import {
  emptyHistory,
  record,
  redo,
  undo,
  undoShortcut,
  type EditHistory,
} from "./edit-history";
import { Button } from "@/components/ui/button";
import { StateChip } from "./common/StateChip";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import type { Issue, OperationRecord, Step, Workflow } from "./types";
import { PricingBlock, roleIcon, type BlockData } from "./PricingBlock";
import { WorkflowCanvas } from "./WorkflowCanvas";
import { CasePathNote } from "./CasePathNote";
import { casePath, connectionKey, type CaseStep } from "./case-path";
import { authoringWire } from "./workflow-authoring";
import {
  addNextBlock,
  blockFact,
  connectBlocks,
  openExits,
  disconnectBlocks,
  emptyPricingWorkflow,
  moveBlocks,
  nodeRole,
  outputPorts,
  placeBlock,
  portLabels,
  pricingPalette,
  removeBlock,
  splitIssues,
  requestFieldsRead,
  updateBlock,
  type PaletteEntry,
  type Port,
  type PricingBlueprint,
} from "./pricing-authoring";
import "./pricing-canvas.css";

export type PricingApi = <T>(
  path: string,
  method?: string,
  body?: unknown,
) => Promise<T>;

export type PricingCanvasProps = {
  /** App's `api` helper: paths are relative to `/api`. */
  api: PricingApi;
  /** App's `/api/catalog` records, refreshed by App after approvals. */
  catalog: OperationRecord[];
  /** A saved draft of the pricing review to resume; omit for an empty canvas. */
  initial?: Workflow | null;
  editable: boolean;
  /** Persist the draft (App PUTs `/workflows/{id}`). Errors are shown here. */
  onSave?: (spec: Workflow) => Promise<void>;
  /** Called after every edit with the current definition. */
  onChange?: (spec: Workflow) => void;
  /** One example case's recorded steps, to draw its path on the saved draft. */
  path?: { name: string; steps: CaseStep[] } | null;
  highlightedRole?: string | null;
  /** Called when the person dismisses that path from the canvas. */
  onClearPath?: () => void;
};

const nodeTypes = { pricing: PricingBlock };
const checkTone = {
  unchecked: "neutral",
  stale: "attention",
  problems: "danger",
  accepted: "success",
} as const;

const newId = () => `block-${crypto.randomUUID().slice(0, 8)}`;
const connectionTail = (target: string, port: Port) =>
  `${target}${port === "next" ? "" : ` via ${portLabels[port]}`}`;

export function PricingCanvas(props: PricingCanvasProps) {
  return (
    <ReactFlowProvider>
      <PricingBoard {...props} />
    </ReactFlowProvider>
  );
}

function PricingBoard({
  api,
  catalog,
  initial,
  editable,
  onSave,
  onChange,
  path,
  highlightedRole,
  onClearPath,
}: PricingCanvasProps) {
  const [blueprint, setBlueprint] = useState<PricingBlueprint | null>(null);
  const [spec, setSpec] = useState<Workflow | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [checked, setChecked] = useState<string | null>(null);
  const [feedback, setFeedback] = useState("");
  const [notice, setNotice] = useState("");
  const [busyAction, setBusyAction] = useState<"check" | "save" | null>(null);
  const busy = busyAction !== null;
  const running = useRef(false);
  const [showList, setShowList] = useState(false);
  const blockListHeading = useRef<HTMLHeadingElement>(null);
  // What the review was before each recent edit. Every edit goes through `edit`, so one
  // edit is one step back. `stepped` counts the steps taken, so that a block's settings
  // are read again from the review they now belong to.
  const [history, setHistory] = useState<EditHistory<Workflow>>(emptyHistory);
  const [stepped, setStepped] = useState(0);
  const focusSettings = useRef(false);
  const undoButton = useRef<HTMLButtonElement>(null);
  const redoButton = useRef<HTMLButtonElement>(null);
  const steppedWith = useRef<"undo" | "redo">("undo");
  useEffect(() => {
    // A step that took the focused control off the page leaves the keyboard on its button.
    if (stepped && document.activeElement === document.body)
      (steppedWith.current === "undo" ? undoButton : redoButton).current?.focus();
  }, [stepped]);

  useEffect(() => {
    let live = true;
    api<PricingBlueprint>("/pricing-review/blueprint")
      .then((value) => {
        if (!live) return;
        setBlueprint(value);
        setSpec(
          initial ? structuredClone(initial) : emptyPricingWorkflow(value),
        );
      })
      .catch((error: unknown) => {
        if (live) setFeedback(message(error));
      });
    return () => {
      live = false;
    };
    // The blueprint and the starting draft are read once per mounted canvas.
  }, [api]);

  const palette = useMemo(
    () => (blueprint ? pricingPalette(blueprint, catalog) : []),
    [blueprint, catalog],
  );
  const kindLabels = useMemo(
    () =>
      new Map(palette.map((entry) => [entry.role ?? entry.key, entry.label])),
    [palette],
  );
  const { byNode, form } = useMemo(
    () => (spec ? splitIssues(issues, spec) : { byNode: new Map(), form: [] }),
    [issues, spec],
  );
  const stale = !!spec && checked !== null && checked !== authoringWire(spec);
  // The server accepted the whole review at the last check, and nothing has changed.
  const accepted = checked !== null && !stale && issues.length === 0;
  const shown = useMemo(
    () => (path && spec ? casePath(path.name, path.steps, spec.edges) : null),
    [path, spec],
  );

  // A "+" on an exit chooses that block and exit in its settings; nothing is added yet.
  const [quickAdd, setQuickAdd] = useState<{ id: string; port: Port } | null>(null);
  const chooseExit = useCallback((id: string, port: Port) => {
    setSelected(id);
    setQuickAdd({ id, port });
  }, []);
  const canAdd = editable && !busy;
  const highlightedId = highlightedRole && spec && blueprint
    ? spec.nodes.find((step) => nodeRole(step, blueprint) === highlightedRole)?.id
    : undefined;

  const nodes = useMemo<FlowNode<BlockData>[]>(() => {
    if (!spec || !blueprint) return [];
    return spec.nodes.map((step) => {
      const role = nodeRole(step, blueprint);
      return {
        id: step.id,
        type: "pricing",
        className: step.id === highlightedId ? "comparison-first" : undefined,
        position: step.position,
        selected: step.id === selected,
        ariaLabel: step.label,
        data: {
          step,
          icon: role ? roleIcon[role] : "api",
          kindLabel:
            (role ? kindLabels.get(role) : `Registered: ${step.label}`) ??
            "Block",
          ports: outputPorts(step, blueprint),
          issues: byNode.get(step.id) ?? [],
          fact: step.id === highlightedId ? "First differing step" : blockFact(step, role),
          accepted,
          path: shown
            ? shown.order.includes(step.id)
              ? "reached"
              : "missed"
            : null,
          open: canAdd ? openExits(step, spec, blueprint) : [],
          onChooseExit: canAdd ? (port: Port) => chooseExit(step.id, port) : undefined,
        },
      };
    });
  }, [spec, blueprint, selected, kindLabels, byNode, accepted, shown, canAdd, chooseExit, highlightedId]);
  const edges = useMemo<FlowEdge[]>(() => {
    const names = new Map((spec?.nodes ?? []).map((n) => [n.id, n.label]));
    return (spec?.edges ?? []).map((edge) => {
      const adjacent = edge.source === selected || edge.target === selected;
      const took = shown?.taken.includes(connectionKey(edge));
      const exit = edge.port === "next" ? "" : portLabels[edge.port];
      return {
        id: `${edge.source}:${edge.port}:${edge.target}`,
        source: edge.source,
        sourceHandle: edge.port,
        target: edge.target,
        type: "default",
        ariaLabel: `${names.get(edge.source) ?? "A block"} to ${names.get(edge.target) ?? "a block"}${exit && `, ${exit} exit`}`,
        className: shown
          ? took
            ? "is-taken"
            : "is-not-taken"
          : adjacent
            ? "is-adjacent"
            : undefined,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: shown
            ? took
              ? "var(--selected-ink)"
              : "var(--graph-line)"
            : adjacent
              ? "var(--focus)"
              : "var(--graph-line)",
        },
      };
    });
  }, [spec, selected, shown]);

  if (!blueprint || !spec) {
    return (
      <section className="pricing-canvas" aria-label="Pricing review canvas">
        {feedback ? (
          <p role="alert" className="inline-error">
            {feedback}
          </p>
        ) : (
          <p className="field-hint">Loading the pricing review blueprint.</p>
        )}
      </section>
    );
  }

  const edit = (change: (current: Workflow) => Workflow, announcement = "") => {
    if (!editable) return;
    try {
      const next = change(spec);
      if (next === spec) return;
      setHistory((held) => record(held, spec));
      setSpec(next);
      setFeedback("");
      setNotice(announcement);
      onChange?.(next);
      return next;
    } catch (error) {
      setFeedback(message(error));
    }
  };
  const place = (entry: PaletteEntry) => {
    const id = newId();
    const next = edit((current) => placeBlock(current, blueprint, entry, id));
    const added = next?.nodes.find((node) => node.id === id);
    if (added) {
      setNotice(`Added ${added.label}`);
      setSelected(id);
    }
  };
  const addNext = (source: Step, port: Port, entry: PaletteEntry) => {
    const id = newId();
    const next = edit((current) =>
      addNextBlock(current, blueprint, entry, id, source.id, port),
    );
    const added = next?.nodes.find((node) => node.id === id);
    if (!added) return;
    setNotice(
      `Added ${added.label} and connected ${source.label} to ${connectionTail(added.label, port)}.`,
    );
    // The controls that were used leave with the old selection: focus follows to the
    // new block's settings.
    focusSettings.current = true;
    setSelected(id);
  };
  const connect = (source: string, port: Port, target: string) => {
    const from = spec.nodes.find((node) => node.id === source)?.label ?? source;
    const to = spec.nodes.find((node) => node.id === target)?.label ?? target;
    edit(
      (current) => connectBlocks(current, blueprint, source, port, target),
      `Connected ${from} to ${connectionTail(to, port)}.`,
    );
  };
  const run = async (
    action: "check" | "save",
    label: string,
    task: () => Promise<void>,
  ) => {
    if (!editable || running.current) return;
    if (!spec.nodes.length) {
      setFeedback(
        `Place at least one block on the canvas before you ${label}.`,
      );
      return;
    }
    running.current = true;
    setBusyAction(action);
    setFeedback("");
    setNotice("");
    try {
      await task();
    } catch (error) {
      setFeedback(message(error));
    } finally {
      running.current = false;
      setBusyAction(null);
    }
  };
  const check = () =>
    run("check", "check the workflow", async () => {
      const wire = authoringWire(spec);
      const result = await api<{ valid: boolean; issues: Issue[] }>(
        "/validate",
        "POST",
        wire,
      );
      setIssues(result.issues);
      setChecked(wire);
      const first = result.issues.find((i) => i.node_id)?.node_id;
      if (first && spec.nodes.some((n) => n.id === first)) setSelected(first);
      setNotice(
        result.valid
          ? "The server accepted this pricing review."
          : `The server found ${result.issues.length} problem${result.issues.length === 1 ? "" : "s"}. Fix the marked blocks and check again.`,
      );
    });
  const save = () =>
    run("save", "save the draft", async () => {
      await onSave?.(spec);
      setNotice("Draft saved.");
    });

  const current = spec.nodes.find((n) => n.id === selected) ?? null;
  const locked = !editable || busy;
  const step = (direction: "undo" | "redo") => {
    if (locked) return;
    const moved =
      direction === "undo" ? undo(history, spec) : redo(history, spec);
    if (!moved) return;
    steppedWith.current = direction;
    setHistory(moved.history);
    setSpec(moved.value);
    setStepped((count) => count + 1);
    setFeedback("");
    setNotice(
      direction === "undo" ? "Undid the last edit." : "Redid the last edit.",
    );
    onChange?.(moved.value);
  };
  // Where the draft stands with the server, said beside the heading. The live region
  // below announces each change; these words stay put for anyone who looks later.
  const checkState =
    checked === null
      ? "unchecked"
      : stale
        ? "stale"
        : issues.length
          ? "problems"
          : "accepted";
  // Every problem the last check placed on a block, in the order of the blocks.
  const blockProblems = spec.nodes.flatMap((step) =>
    (byNode.get(step.id) ?? []).map((issue: Issue) => ({
      id: step.id,
      label: step.label,
      message: issue.message,
    })),
  );

  return (
    <section
      className="pricing-canvas"
      aria-label="Pricing review canvas"
      onKeyDown={(event) => {
        const target = event.target;
        const inTextField =
          target instanceof HTMLTextAreaElement ||
          (target instanceof HTMLInputElement &&
            !["button", "checkbox", "radio", "submit"].includes(target.type)) ||
          (target instanceof HTMLElement && target.isContentEditable);
        const asked = undoShortcut(event, inTextField);
        if (!asked) return;
        event.preventDefault();
        step(asked);
      }}
    >
      <div className="pricing-toolbar">
        <div>
          <div className="pricing-title">
            <h2 id="pricing-build-title" tabIndex={-1}>
              {editable ? "Build" : "Pricing workflow"}
            </h2>
            {editable && (
              <StateChip
                data-check-state={checkState}
                tone={checkTone[checkState]}
                icon={
                  checkState === "accepted" ? (
                    <CircleCheck size={14} aria-hidden="true" />
                  ) : checkState === "problems" ? (
                    <OctagonAlert size={14} aria-hidden="true" />
                  ) : (
                    <CircleHelp size={14} aria-hidden="true" />
                  )
                }
              >
                {checkState === "accepted"
                  ? "Accepted by the server"
                  : checkState === "problems"
                    ? `${issues.length} problem${issues.length === 1 ? "" : "s"}`
                    : checkState === "stale"
                      ? "Not checked since your changes"
                      : "Not checked yet"}
              </StateChip>
            )}
          </div>
          <p className="field-hint">
            {editable
              ? "Inputs and connections between blocks come from the pricing review blueprint. Place, connect and name the blocks. The server checks the result."
              : "Select a block to inspect its settings or choose a saved example to see its path."}
          </p>
        </div>
        <div className="pricing-actions">
          <div role="group" aria-label="Builder view" className="segmented">
            <Button
              type="button"
              variant={showList ? "outline" : "default"}
              aria-pressed={!showList}
              onClick={() => setShowList(false)}
            >
              Canvas
            </Button>
            <Button
              type="button"
              variant={showList ? "default" : "outline"}
              aria-pressed={showList}
              onClick={() => setShowList(true)}
            >
              Block list
            </Button>
          </div>
          {editable && (
            <div role="group" aria-label="Edit history" className="segmented">
              <Button
                ref={undoButton}
                type="button"
                variant="outline"
                className="aria-disabled:opacity-50"
                aria-label="Undo last edit"
                title="Undo last edit"
                aria-keyshortcuts="Control+Z Meta+Z"
                aria-disabled={busy || !history.past.length}
                onClick={() => step("undo")}
              >
                <Undo2 size={15} aria-hidden="true" />
              </Button>
              <Button
                ref={redoButton}
                type="button"
                variant="outline"
                className="aria-disabled:opacity-50"
                aria-label="Redo last edit"
                title="Redo last edit"
                aria-keyshortcuts="Control+Shift+Z Meta+Shift+Z Control+Y"
                aria-disabled={busy || !history.future.length}
                onClick={() => step("redo")}
              >
                <Redo2 size={15} aria-hidden="true" />
              </Button>
            </div>
          )}
          {editable && (
            <Button
              type="button"
              className="aria-disabled:opacity-50"
              onClick={check}
              aria-disabled={busy}
              aria-busy={busyAction === "check"}
            >
              Check with server
            </Button>
          )}
          {onSave && (
            <Button
              type="button"
              variant="outline"
              className="aria-disabled:opacity-50"
              onClick={save}
              disabled={!editable}
              aria-disabled={busy}
              aria-busy={busyAction === "save"}
            >
              Save draft
            </Button>
          )}
        </div>
      </div>
      <div className="pricing-status">
        <p role="status" aria-atomic="true">
          {notice}
        </p>
        {stale && (
          <p className="field-hint">
            Changed since the last check. Check again to confirm your fixes.
          </p>
        )}
      </div>
      {(feedback || form.length > 0) && (
        <div role="alert" className="pricing-form-feedback">
          {feedback && <p>{feedback}</p>}
          {form.length > 0 && (
            <ul aria-label="Workflow problems">
              {form.map((issue, index) => (
                <li key={index}>{issue.message}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {blockProblems.length > 0 && (
        <div className="pricing-problems">
          <p id="pricing-problems-title">
            <OctagonAlert size={14} aria-hidden="true" /> Problems to fix
          </p>
          <ul role="list" aria-labelledby="pricing-problems-title">
            {blockProblems.map((problem, index) => (
              <li key={index}>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => setSelected(problem.id)}
                >
                  <span>
                    <strong>{problem.label}</strong>: {problem.message}
                  </span>
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div
        className={
          showList ? "pricing-layout pricing-layout--list" : "pricing-layout"
        }
      >
        <aside className="pricing-palette" aria-label="Blocks you can add">
          <h3>Add a block</h3>
          <ul role="list">
            {palette.map((entry) => (
              <li key={entry.key}>
                <Button
                  type="button"
                  variant="outline"
                  disabled={locked || !entry.available}
                  aria-describedby={`palette-${entry.key}`}
                  onClick={() => place(entry)}
                >
                  Add {entry.label}
                </Button>
                <p id={`palette-${entry.key}`} className="field-hint">
                  {entry.detail}
                  {entry.status && ` ${entry.status}`}
                </p>
              </li>
            ))}
          </ul>
        </aside>
        {!showList && (
          <div className="flow-canvas pricing-flow">
            {shown && (
              <CasePathNote
                path={shown}
                labels={new Map(spec.nodes.map((n) => [n.id, n.label]))}
                onClear={onClearPath}
              />
            )}
            {spec.nodes.length === 0 && (
              <p className="pricing-empty">
                The canvas is empty. Add blocks from the list to build the
                review.
              </p>
            )}
            <WorkflowCanvas
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              editable={!locked}
              noun="block"
              minFitZoom={0.75}
              edgesFocusable={false}
              onStepSelect={setSelected}
              onNodeClick={(_, node) => setSelected(node.id)}
              onPositionsCommit={(positions) =>
                edit((s) => moveBlocks(s, positions))
              }
              onConnect={(connection: Connection) =>
                connect(
                  connection.source,
                  (connection.sourceHandle ?? "next") as Port,
                  connection.target,
                )
              }
            />
          </div>
        )}
        <aside className="pricing-inspector" aria-label="Block settings">
          <h3
            id="pricing-block-list-title"
            ref={blockListHeading}
            tabIndex={-1}
          >
            Blocks on the canvas
          </h3>
          {highlightedRole && !highlightedId && (
            <p id={`comparison-block-${highlightedRole}`} tabIndex={-1}>
              First differing step · {kindLabels.get(highlightedRole) ?? highlightedRole} is absent from this draft.
            </p>
          )}
          {spec.nodes.length === 0 ? (
            <p className="field-hint">No blocks yet.</p>
          ) : (
            <ul
              className="pricing-block-list"
              role="list"
              aria-labelledby="pricing-block-list-title"
            >
              {spec.nodes.map((step) => {
                const count = byNode.get(step.id)?.length ?? 0;
                return (
                  <li key={step.id}>
                    <Button
                      type="button"
                      variant="ghost"
                      aria-pressed={step.id === selected}
                      id={step.id === highlightedId ? `comparison-block-${highlightedRole}` : undefined}
                      aria-current={step.id === highlightedId ? "step" : undefined}
                      onClick={() => setSelected(step.id)}
                    >
                      {step.label}
                      {step.id === highlightedId && " · First differing step"}
                      {count > 0 &&
                        ` · ${count} problem${count === 1 ? "" : "s"}`}
                    </Button>
                  </li>
                );
              })}
            </ul>
          )}
          {current && (
            <BlockSettings
              key={`${current.id}:${stepped}`}
              step={current}
              spec={spec}
              blueprint={blueprint}
              issues={byNode.get(current.id) ?? []}
              disabled={locked}
              onEdit={edit}
              onConnect={(port, target) => connect(current.id, port, target)}
              addable={palette.filter((entry) => entry.available)}
              onAddNext={(port, entry) => addNext(current, port, entry)}
              focusHeading={focusSettings}
              startExit={quickAdd?.id === current.id ? quickAdd.port : undefined}
              onExitStarted={() => setQuickAdd(null)}
              onRemoved={() => {
                setSelected(null);
                blockListHeading.current?.focus();
              }}
            />
          )}
        </aside>
      </div>
    </section>
  );
}

function BlockSettings({
  step,
  spec,
  blueprint,
  issues,
  disabled,
  onEdit,
  onConnect,
  addable,
  onAddNext,
  focusHeading,
  startExit,
  onExitStarted,
  onRemoved,
}: {
  step: Step;
  spec: Workflow;
  blueprint: PricingBlueprint;
  issues: Issue[];
  disabled: boolean;
  onEdit: (
    change: (current: Workflow) => Workflow,
    announcement?: string,
  ) => void;
  onConnect: (port: Port, target: string) => void;
  /** The blocks that can be added, and what adds one after an exit of this block. */
  addable: PaletteEntry[];
  onAddNext: (port: Port, entry: PaletteEntry) => void;
  /** Set when these settings were opened by adding this block from another's exit. */
  focusHeading: { current: boolean };
  /** An exit chosen with its "+" on the canvas: preset it and go to the block to add. */
  startExit?: Port;
  onExitStarted: () => void;
  onRemoved: () => void;
}) {
  const role = nodeRole(step, blueprint);
  const ports = outputPorts(step, blueprint);
  const others = spec.nodes.filter((n) => n.id !== step.id);
  const [label, setLabel] = useState(step.label);
  const [minutes, setMinutes] = useState(
    String((step.review?.expires_after_seconds ?? 3600) / 60),
  );
  const [port, setPort] = useState<Port>(ports[0] ?? "next");
  const [target, setTarget] = useState(others[0]?.id ?? "");
  const targetSelect = useRef<HTMLSelectElement>(null);
  const settingsHeading = useRef<HTMLHeadingElement>(null);
  const name = (id: string) => spec.nodes.find((n) => n.id === id)?.label ?? id;
  const outgoing = spec.edges.filter((e) => e.source === step.id);
  const base = `block-${step.id}`;
  const open = openExits(step, spec, blueprint);
  const [exit, setExit] = useState<Port | "">("");
  const [adding, setAdding] = useState("");
  const from = open.includes(exit as Port) ? (exit as Port) : open[0];
  const chosen = addable.find((entry) => entry.key === adding) ?? addable[0];
  useEffect(() => {
    if (!focusHeading.current) return;
    focusHeading.current = false;
    settingsHeading.current?.focus();
  }, [focusHeading]);
  const addingSelect = useRef<HTMLSelectElement>(null);
  // Before paint, so the chosen exit shows at once and the keyboard is already there.
  useLayoutEffect(() => {
    if (!startExit) return;
    setExit(startExit);
    addingSelect.current?.focus();
    onExitStarted();
  }, [startExit, onExitStarted]);

  return (
    <div className="pricing-settings">
      <h3 ref={settingsHeading} tabIndex={-1}>
        {step.label}
      </h3>
      {issues.length > 0 && (
        <div role="alert" className="pricing-form-feedback">
          <p>The server refused this block:</p>
          <ul>
            {issues.map((issue, index) => (
              <li key={index}>{issue.message}</li>
            ))}
          </ul>
        </div>
      )}
      <form
        className="workflow-input-form"
        onSubmit={(event) => {
          event.preventDefault();
          onEdit((s) =>
            updateBlock(s, blueprint, step.id, {
              label,
              ...(step.kind === "review"
                ? { expiresMinutes: Number(minutes) }
                : {}),
            }),
          );
        }}
      >
        <Field label="Block name" htmlFor={`${base}-label`}>
          <Input
            id={`${base}-label`}
            value={label}
            maxLength={60}
            readOnly={disabled}
            onChange={(event) => setLabel(event.target.value)}
          />
        </Field>
        {step.kind === "condition" && (
          <p className="field-hint">
            Checks whether the request field{" "}
            {Object.values(step.bindings)
              .map((b) => (b.path ?? []).join(" → ") || b.field)
              .join(", ")}{" "}
            equals {String(step.equals)}. Yes goes to the in-flight check.
          </p>
        )}
        {step.kind === "review" && (
          <Field
            label="Decision window (minutes)"
            htmlFor={`${base}-minutes`}
            hint={`How long the reviewer has to decide, from 1 to 1440 minutes. Evidence older than ${Math.round((step.review?.evidence_max_age_seconds ?? 0) / 60)} minutes is refused; the pricing review sets that limit.`}
          >
            <Input
              id={`${base}-minutes`}
              type="number"
              min={1}
              max={1440}
              step={1}
              value={minutes}
              readOnly={disabled}
              onChange={(event) => setMinutes(event.target.value)}
            />
          </Field>
        )}
        <Button type="submit" variant="outline" disabled={disabled}>
          Apply settings
        </Button>
      </form>
      {role === "summary" && (
        <p className="field-hint pricing-reads">
          Reads the request fields {requestFieldsRead(step).join(" and ")}.
          These are set by the pricing review. The summary is a draft for the
          reviewer only; it does not set the route or the saved result.
        </p>
      )}
      {ports.length > 0 && others.length > 0 && (
        <fieldset className="pricing-fieldset" disabled={disabled}>
          <legend>Connect this block</legend>
          {ports.length > 1 && (
            <Field label="From" htmlFor={`${base}-port`}>
              <select
                id={`${base}-port`}
                className="pricing-select"
                value={port}
                onChange={(event) => setPort(event.target.value as Port)}
              >
                {ports.map((p) => (
                  <option key={p} value={p}>
                    {portLabels[p]}
                  </option>
                ))}
              </select>
            </Field>
          )}
          <Field label="To" htmlFor={`${base}-target`}>
            <select
              id={`${base}-target`}
              className="pricing-select"
              ref={targetSelect}
              value={target}
              onChange={(event) => setTarget(event.target.value)}
            >
              {others.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.label}
                </option>
              ))}
            </select>
          </Field>
          <Button
            type="button"
            variant="outline"
            onClick={() =>
              onConnect(
                port,
                others.some((n) => n.id === target) ? target : others[0].id,
              )
            }
          >
            Connect
          </Button>
        </fieldset>
      )}
      {open.length > 0 && chosen && (
        <fieldset className="pricing-fieldset" disabled={disabled}>
          <legend>Add the next block</legend>
          {open.length > 1 && (
            <Field label="Exit to continue from" htmlFor={`${base}-exit`}>
              <select
                id={`${base}-exit`}
                className="pricing-select"
                value={from}
                onChange={(event) => setExit(event.target.value as Port)}
              >
                {open.map((p) => (
                  <option key={p} value={p}>
                    {portLabels[p]}
                  </option>
                ))}
              </select>
            </Field>
          )}
          <Field label="Block to add" htmlFor={`${base}-adding`}>
            <select
              id={`${base}-adding`}
              ref={addingSelect}
              className="pricing-select"
              value={chosen.key}
              onChange={(event) => setAdding(event.target.value)}
            >
              {addable.map((entry) => (
                <option key={entry.key} value={entry.key}>
                  {entry.label}
                </option>
              ))}
            </select>
          </Field>
          <Button
            type="button"
            variant="outline"
            onClick={() => onAddNext(from, chosen)}
          >
            Add and connect
          </Button>
        </fieldset>
      )}
      {outgoing.length > 0 && (
        <ul
          className="pricing-connections"
          role="list"
          aria-label="Connections from this block"
        >
          {outgoing.map((edge) => (
            <li key={`${edge.port}:${edge.target}`}>
              <span>
                {edge.port === "next" ? "" : `${portLabels[edge.port]}: `}
                {name(edge.target)}
              </span>
              <Button
                type="button"
                variant="ghost"
                disabled={disabled}
                aria-label={`Remove connection to ${name(edge.target)}`}
                onClick={() => {
                  onEdit(
                    (s) => disconnectBlocks(s, edge),
                    `Removed connection from ${step.label} to ${connectionTail(name(edge.target), edge.port)}.`,
                  );
                  (targetSelect.current ?? settingsHeading.current)?.focus();
                }}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      <Button
        type="button"
        variant="outline"
        disabled={disabled}
        onClick={() => {
          onEdit(
            (s) => removeBlock(s, blueprint, step.id),
            `Removed ${step.label}`,
          );
          onRemoved();
        }}
      >
        Remove block
      </Button>
    </div>
  );
}

function message(error: unknown): string {
  return error instanceof Error && error.message
    ? error.message
    : "The server could not complete this request.";
}
