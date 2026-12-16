import { guidelineOutputFields } from "../../../../packages/workflow-studio-client/src/release-contract";
import {
  SlidersHorizontal,
  FileJson,
  Network,
  CircleHelp,
  Copy,
  Plus,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Choice, Field } from "@/components/ui/field";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  ConnectionDetails,
  executionConnectionId,
  executionExitLabels,
} from "@/ConnectionDetails";
import { ProviderIdentity } from "@/provider-identity";
import { WorkflowGlyph } from "@/workflow-icons";
import { pretty } from "@/common/workflow-json";
import type { WorkspaceState } from "@/useStudioWorkspace";
import { returnedWords } from "@/decision-words";

export function StepInspector({
  bind,
  busy,
  canAuthor,
  catalog,
  connect,
  connectionDestination,
  connectionFrom,
  connectionPort,
  connectionSource,
  connectionTo,
  edit,
  inspectorOpen,
  issues,
  logicInspectorTrigger,
  markStepSelected,
  op,
  openLogic,
  operations,
  selectConnection,
  selected,
  selectedConnection,
  selectedEdgeId,
  setConnectionFrom,
  setConnectionPort,
  setConnectionSelection,
  setConnectionTo,
  setError,
  sourceOptions,
  spec,
  step,
  stepCategory,
  stepLogic,
  stepsById,
  updateNode,
}: WorkspaceState["stepInspector"] & {
  spec: NonNullable<WorkspaceState["spec"]>;
}) {
  return (
    <aside
      id="step-inspector"
      className="inspector-panel"
      aria-label="Step configuration"
      hidden={!inspectorOpen}
      tabIndex={-1}
    >
      <div className="panel-heading">
        <div>
          <span className="inspector-label">
            {selectedConnection ? "Connection inspector" : "Step inspector"}
          </span>
          <h2>
            {selectedConnection
              ? "Execution connection"
              : step
                ? step.label
                : "Select a step"}
          </h2>
          {!selectedConnection && stepCategory && (
            <div className="inspector-step-category">
              {step?.kind === "operation" ? (
                <ProviderIdentity connection={op?.connection} compact />
              ) : (
                stepCategory.label
              )}
            </div>
          )}
        </div>
      </div>
      {spec.edges.length > 0 && (
        <div className="inspector-edge-picker">
          <Choice
            label="Inspect execution connection"
            placeholder="Inspect a connection"
            value={selectedEdgeId ?? ""}
            onChange={(id) =>
              id === "back-to-step"
                ? setConnectionSelection(null)
                : selectConnection(id)
            }
            items={[
              ...(selectedConnection
                ? [
                    {
                      value: "back-to-step",
                      label: "Back to step configuration",
                    },
                  ]
                : []),
              ...spec.edges.map((edge) => ({
                value: executionConnectionId(edge),
                label: `${stepsById.get(edge.source)?.label ?? edge.source} → ${stepsById.get(edge.target)?.label ?? edge.target} · ${executionExitLabels[edge.port]}`,
              })),
            ]}
          />
        </div>
      )}
      {selectedConnection ? (
        <ConnectionDetails
          edge={selectedConnection}
          source={connectionSource}
          destination={connectionDestination}
          sourceConnection={
            connectionSource?.operation
              ? operations[connectionSource.operation]?.connection
              : undefined
          }
          destinationConnection={
            connectionDestination?.operation
              ? operations[connectionDestination.operation]?.connection
              : undefined
          }
        />
      ) : step ? (
        <Tabs defaultValue="configure" key={selected}>
          <TabsList
            className="inspector-tabs"
            aria-label="Step inspector views"
          >
            <TabsTrigger value="configure">
              <SlidersHorizontal size={14} aria-hidden="true" />
              Configure
            </TabsTrigger>
            <TabsTrigger value="contract">
              <FileJson size={14} aria-hidden="true" />
              Contract
            </TabsTrigger>
          </TabsList>
          <TabsContent value="configure">
            <fieldset
              className="inspector-body min-w-0 border-0"
              aria-label="Step configuration fields"
              aria-describedby={
                canAuthor ? undefined : "authoring-permission-note"
              }
              disabled={!canAuthor}
            >
              <div className="inspector-identity">
                <Field label="Step name" htmlFor="step-name">
                  <Input
                    id="step-name"
                    value={step.label}
                    onChange={(e) => updateNode({ label: e.target.value })}
                  />
                </Field>
                <div className="meta-row">
                  <span>Step ID</span>
                  <code>{step.id}</code>
                </div>
                {op && (
                  <p className="operation-description">{op.description}</p>
                )}
              </div>
              {step.kind === "review" && step.review && (
                <div className="inspector-section inspector-policy">
                  <h3 className="inspector-section-title">
                    <WorkflowGlyph kind="review" size={16} /> Review policy
                  </h3>
                  <p className="section-description">
                    One independent reviewer. Approval continues to the exact
                    saved result; a return ends the run.
                  </p>
                  <Field
                    label="Review expiry (seconds)"
                    htmlFor="review-expiry"
                  >
                    <Input
                      id="review-expiry"
                      type="number"
                      min={60}
                      max={86400}
                      value={step.review.expires_after_seconds}
                      onChange={(event) =>
                        updateNode({
                          review: {
                            ...step.review!,
                            expires_after_seconds: Number(event.target.value),
                          },
                        })
                      }
                    />
                  </Field>
                  <Field
                    label="Evidence age limit (seconds)"
                    htmlFor="review-evidence-age"
                  >
                    <Input
                      id="review-evidence-age"
                      type="number"
                      min={60}
                      max={86400}
                      value={step.review.evidence_max_age_seconds}
                      onChange={(event) =>
                        updateNode({
                          review: {
                            ...step.review!,
                            evidence_max_age_seconds: Number(
                              event.target.value,
                            ),
                          },
                        })
                      }
                    />
                  </Field>
                </div>
              )}
              {stepLogic && (
                <div className="inspector-section">
                  <h3 className="inspector-section-title">
                    <WorkflowGlyph kind="logic" size={16} /> Pinned rule
                  </h3>
                  <p>
                    {stepLogic.definition.label} · Version {stepLogic.version}
                  </p>
                  <p className="section-description">
                    {stepLogic.definition.evaluator}
                  </p>
                  <Button
                    ref={logicInspectorTrigger}
                    variant="outline"
                    size="sm"
                    disabled={!!busy}
                    onClick={(event) => openLogic(event.currentTarget, step)}
                  >
                    Compare rule versions
                  </Button>
                </div>
              )}
              {step.kind === "condition" && (
                <div className="inspector-section">
                  <h3 className="inspector-section-title">
                    <WorkflowGlyph kind="condition" size={16} /> Condition
                  </h3>
                  <Field label="Equals">
                    <Input
                      aria-label="Condition equals"
                      value={String(step.equals ?? "")}
                      onChange={(e) => updateNode({ equals: e.target.value })}
                    />
                  </Field>
                </div>
              )}
              <div className="inspector-section">
                <h3 className="inspector-section-title">
                  <Network size={16} aria-hidden="true" /> Input mapping
                </h3>
                <p className="section-description">
                  {step.guideline_operation
                    ? "The pricing check supplies context for each line."
                    : "Choose where each field comes from."}
                </p>
                {step.kind === "review" && step.review && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!!busy || !canAuthor}
                    onClick={() => {
                      const target = spec.nodes.find(
                        (n) => n.kind === "publish",
                      );
                      if (target)
                        updateNode({
                          bindings: structuredClone(target.bindings),
                        });
                    }}
                  >
                    <Copy size={15} aria-hidden="true" /> Copy saved result
                    fields
                  </Button>
                )}
                {(
                  (
                    op?.inputs ??
                    (step.guideline_operation
                      ? []
                      : stepLogic?.definition.inputs)
                  )?.map((f) => f.name) ||
                  (step.kind === "condition"
                    ? ["value"]
                    : Object.keys(step.bindings))
                ).map((field, fieldIndex) => (
                  <Field
                    key={
                      ["publish", "review"].includes(step.kind)
                        ? fieldIndex
                        : field
                    }
                    label={
                      ["publish", "review"].includes(step.kind)
                        ? "Result field"
                        : field
                    }
                  >
                    {["publish", "review"].includes(step.kind) && (
                      <div className="result-mapping-name">
                        <Input
                          aria-label={`Result field name ${field}`}
                          value={field}
                          maxLength={64}
                          onChange={(event) => {
                            const name = event.target.value;
                            if (name !== field && name in step.bindings) {
                              setError("Result field names must be unique.");
                              return;
                            }
                            updateNode({
                              bindings: Object.fromEntries(
                                Object.entries(step.bindings).map(
                                  ([key, value]) => [
                                    key === field ? name : key,
                                    value,
                                  ],
                                ),
                              ),
                            });
                          }}
                        />
                        <Button
                          variant="ghost"
                          size="sm"
                          aria-label={`Remove result field ${field}`}
                          disabled={!!busy}
                          onClick={() =>
                            updateNode({
                              bindings: Object.fromEntries(
                                Object.entries(step.bindings).filter(
                                  ([key]) => key !== field,
                                ),
                              ),
                            })
                          }
                        >
                          <X size={14} />
                        </Button>
                      </div>
                    )}
                    <Choice
                      label={`Map ${field}`}
                      value={
                        step.bindings[field]
                          ? [
                              step.bindings[field].source,
                              step.bindings[field].field,
                              ...(step.bindings[field].path || []),
                            ].join("|")
                          : ""
                      }
                      items={sourceOptions}
                      onChange={(value) => bind(field, value)}
                    />
                  </Field>
                ))}
                {["publish", "review"].includes(step.kind) && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!!busy || Object.keys(step.bindings).length >= 12}
                    onClick={() => {
                      let suffix = Object.keys(step.bindings).length + 1;
                      while (`field_${suffix}` in step.bindings) suffix++;
                      updateNode({
                        bindings: {
                          ...step.bindings,
                          [`field_${suffix}`]: {
                            source: "input",
                            field: spec.inputs[0]?.name || "value",
                          },
                        },
                      });
                    }}
                  >
                    <Plus size={14} /> Add result field
                  </Button>
                )}
              </div>
              {issues
                .filter((i) => i.node_id === selected)
                .map((i, index) => (
                  <div className="inline-error" key={index}>
                    <CircleHelp size={14} />
                    <p>
                      {i.field && <strong>{i.field}: </strong>}
                      {i.message}
                    </p>
                  </div>
                ))}
              <div className="guardrail-note">
                <ShieldCheck size={16} />
                <div>
                  <strong>Checked again at execution</strong>
                  <p>
                    {op?.connection === "scripted-model"
                      ? "Draft output can be saved as an annotation. It cannot change source facts or make authorization decisions."
                      : "Only approved operations and declared fields can run. Data stays within this synthetic workspace."}
                  </p>
                </div>
              </div>
              <div className="inspector-section inspector-connections">
                <h3 className="inspector-section-title">
                  <Network size={16} aria-hidden="true" /> Connections
                </h3>
                <p className="section-description">
                  Connect steps without dragging.
                </p>
                <div className="connection-fields">
                  <Field label="From">
                    <Choice
                      label="Connection from"
                      value={connectionFrom}
                      onChange={(value) => {
                        setConnectionFrom(value);
                        setConnectionPort(
                          spec.nodes.find((n) => n.id === value)?.kind ===
                            "condition"
                            ? "yes"
                            : spec.nodes.find((n) => n.id === value)?.kind ===
                                "review"
                              ? "approved"
                              : "next",
                        );
                      }}
                      items={spec.nodes
                        .filter((n) => n.kind !== "publish")
                        .map((n) => ({
                          value: n.id,
                          label: n.label,
                        }))}
                    />
                  </Field>
                  <Field label="Exit">
                    <Choice
                      label="Connection exit"
                      value={connectionPort}
                      onChange={setConnectionPort}
                      items={
                        spec.nodes.find((n) => n.id === connectionFrom)
                          ?.kind === "condition"
                          ? [
                              { value: "yes", label: "Yes" },
                              { value: "no", label: "No" },
                            ]
                          : spec.nodes.find((n) => n.id === connectionFrom)
                                ?.kind === "review"
                            ? [
                                {
                                  value: "approved",
                                  label: returnedWords.approvedExit,
                                },
                              ]
                            : [{ value: "next", label: "Next" }]
                      }
                    />
                  </Field>
                  <Field label="To">
                    <Choice
                      label="Connection to"
                      value={connectionTo}
                      onChange={setConnectionTo}
                      items={spec.nodes
                        .filter((n) => n.id !== connectionFrom)
                        .map((n) => ({
                          value: n.id,
                          label: n.label,
                        }))}
                    />
                  </Field>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!connectionFrom || !connectionTo || !!busy}
                    onClick={() =>
                      connect({
                        source: connectionFrom,
                        target: connectionTo,
                        sourceHandle: connectionPort,
                        targetHandle: null,
                      })
                    }
                  >
                    <Network size={14} aria-hidden="true" /> Connect steps
                  </Button>
                </div>
                <ul className="connection-list">
                  {spec.edges
                    .filter(
                      (e) => e.source === selected || e.target === selected,
                    )
                    .map((e) => (
                      <li className="edge-row" key={executionConnectionId(e)}>
                        <span title={`${e.source} → ${e.target}`}>
                          {stepsById.get(e.source)?.label ?? e.source} →{" "}
                          {stepsById.get(e.target)?.label ?? e.target} ·{" "}
                          {executionExitLabels[e.port]}
                        </span>
                        <button
                          type="button"
                          aria-label={`Remove connection ${e.source} to ${e.target}, ${executionExitLabels[e.port]} exit`}
                          onClick={() =>
                            edit((copy) => {
                              copy.edges = copy.edges.filter(
                                (x) =>
                                  x !== e &&
                                  !(
                                    x.source === e.source &&
                                    x.target === e.target &&
                                    x.port === e.port
                                  ),
                              );
                            })
                          }
                        >
                          <X size={13} />
                        </button>
                      </li>
                    ))}
                </ul>
              </div>
              <Button
                variant="ghost"
                size="sm"
                className="delete-step"
                disabled={spec.nodes.length < 2 || !!busy}
                onClick={() => {
                  edit((copy) => {
                    copy.nodes = copy.nodes.filter((n) => n.id !== selected);
                    copy.edges = copy.edges.filter(
                      (e) => e.source !== selected && e.target !== selected,
                    );
                  });
                  markStepSelected(
                    spec.nodes.find((n) => n.id !== selected)?.id || "",
                  );
                }}
              >
                <Trash2 size={14} /> Remove step
              </Button>
            </fieldset>
          </TabsContent>
          <TabsContent value="contract">
            <div className="inspector-body">
              <p className="section-description">
                {op
                  ? "Declared request and response shapes. No source endpoint is contacted."
                  : "This step uses mapped values from preceding steps."}
              </p>
              {op ? (
                <>
                  <p className="section-label">REQUEST</p>
                  <pre
                    className="code-block"
                    tabIndex={0}
                    aria-label="Operation request schema"
                  >
                    {pretty(
                      catalog.find((c) => c.operation.id === op.id)
                        ?.request_schema,
                    )}
                  </pre>
                  <p className="section-label">RESPONSE</p>
                  <pre
                    className="code-block"
                    tabIndex={0}
                    aria-label="Operation response schema"
                  >
                    {pretty(
                      catalog.find((c) => c.operation.id === op.id)
                        ?.response_schema,
                    )}
                  </pre>
                  <p className="section-label">EXAMPLE RESPONSE</p>
                  <pre
                    className="code-block"
                    tabIndex={0}
                    aria-label="Example response JSON"
                  >
                    {pretty(op.fixture_response)}
                  </pre>
                </>
              ) : stepLogic ? (
                <div className="logic-subgroup">
                  <h3>
                    {stepLogic.definition.label} · Version {stepLogic.version}
                  </h3>
                  <dl className="logic-value-list">
                    <div>
                      <dt>Digest</dt>
                      <dd>
                        <code>{stepLogic.digest}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Evaluator</dt>
                      <dd>{stepLogic.definition.evaluator}</dd>
                    </div>
                    {!step.guideline_operation && (
                      <div>
                        <dt>Inputs</dt>
                        <dd>
                          {stepLogic.definition.inputs
                            .map((field) => field.name)
                            .join(", ")}
                        </dd>
                      </div>
                    )}
                    <div>
                      <dt>Outputs</dt>
                      <dd>
                        {(step.guideline_operation
                          ? guidelineOutputFields()
                          : stepLogic.definition.output_fields
                        )
                          .map((field) => field.name)
                          .join(", ")}
                      </dd>
                    </div>
                  </dl>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={(event) => openLogic(event.currentTarget, step)}
                  >
                    Inspect rule versions
                  </Button>
                </div>
              ) : (
                <pre
                  className="code-block"
                  tabIndex={0}
                  aria-label="Step bindings JSON"
                >
                  {pretty(step.bindings)}
                </pre>
              )}
            </div>
          </TabsContent>
        </Tabs>
      ) : (
        <p className="empty-copy">
          Choose a node on the canvas to configure its inputs.
        </p>
      )}
    </aside>
  );
}
