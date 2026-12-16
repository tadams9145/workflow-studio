import { useEffect, useRef, useState } from "react";
import { Minus, Plus, Save } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  addRoleBlock,
  builderEditable,
  draftBlocks,
  optionalChanges,
  placeRoleIssues,
  removeBlock,
  roleLabel,
  shownCheck,
  withOptional,
  type DraftCheck,
  type RemovedRole,
} from "./type-builder";
import { TypeBlockConnections } from "./TypeBlockConnections";
import { TypeBlockFields } from "./TypeBlockFields";
import { TypeTrace } from "./TypeTrace";
import {
  displayedSteps,
  pricingPipeline,
  traceMarks,
  traceWords,
  type BuilderTrace,
} from "./type-trace";
import { TypePicture } from "./TypePicture";
import { typePicture } from "./type-picture";
import type { CatalogItem, Issue, Step, Workflow } from "./types";
import type { TypesApi, WorkflowType } from "./workflow-types";
import "./pricing-cases.css";
import "./certified-type.css";

function Problems({ id, issues }: { id: string; issues: Issue[] }) {
  if (!issues.length) return null;
  return (
    <ul id={id} className="pricing-blockers type-problems">
      {issues.map((issue, index) => (
        <li key={`${issue.code}:${index}`}>{issue.message}</li>
      ))}
    </ul>
  );
}

/**
 * The builder for a draft of a certified type. The author names
 * the workflow and its blocks, connects and disconnects blocks, removes any block and adds a
 * missing one back, and adds or removes an optional block where the type accepts the result
 * (BU-01). The server checks the draft each time it changes and accepts only a graph that fits
 * the type; its problems are shown beside the block each names, a missing block's on its
 * empty row.
 */
export function TypeBuilder({
  api,
  type,
  spec,
  editable,
  dirty,
  busy,
  onChange,
  onSave,
  catalog = [],
  revision,
  trace,
  onClearTrace,
  highlightedRole,
}: {
  /** The catalog's operations, which name the outputs a block may read. */
  catalog?: readonly CatalogItem[];
  revision?: number;
  trace?: BuilderTrace | null;
  onClearTrace?: () => void;
  highlightedRole?: string | null;
  api: TypesApi;
  type: WorkflowType;
  spec: Workflow;
  editable: boolean;
  dirty: boolean;
  busy: boolean;
  onChange: (next: Workflow) => void;
  onSave: () => void;
}) {
  const { definition } = type;
  const outputs = new Map(
    catalog.map((item) => [
      item.operation.id,
      item.operation.outputs.map((field) => field.name),
    ]),
  );
  // The latest answer, with the exact draft it was given for.
  const [check, setCheck] = useState<DraftCheck | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const checks = useRef(0);
  const removed = useRef(new Map<string, RemovedRole>());
  const shown = shownCheck(check, spec);
  const issues = shown.state === "checked" ? shown.issues : null;
  // Nothing can be changed while an action such as a save is in flight.
  const open = builderEditable(editable, busy);

  useEffect(() => {
    const number = ++checks.current;
    const timer = setTimeout(() => {
      api<{ valid: boolean; issues: Issue[] }>(
        spec.schema_version === 4 ? "/logic/validate" : "/validate",
        "POST",
        spec,
      ).then(
        (result) => {
          if (number === checks.current)
            setCheck({ spec, issues: result.issues });
        },
        (failure: Error) => {
          if (number === checks.current)
            setCheck({
              spec,
              failed:
                failure.message ||
                "The draft could not be checked. Try again in a moment.",
            });
        },
      );
    }, 300);
    return () => clearTimeout(timer);
  }, [api, spec]);

  const blocks = draftBlocks(definition, spec);
  const missingRequiredBlock = blocks.roles.some(
    ({ role, node }) => role.required && !node,
  );
  const changes = new Map(
    optionalChanges(definition, spec).map((item) => [item.role.role, item]),
  );
  const present = blocks.roles
    .filter((row) => row.node && !row.role.required)
    .map((row) => row.role.role);
  const placed = placeRoleIssues(issues ?? [], definition, spec);
  const display = displayedSteps(definition, spec);
  const [selection, setSelection] = useState<{
    role: string;
    trace: BuilderTrace | null;
  } | null>(null);
  const current =
    !dirty &&
    trace &&
    trace.workflowId === spec.id &&
    trace.revision === revision
      ? trace
      : null;
  const difference = current?.firstDifference ?? (dirty ? null : highlightedRole);
  const first = display.rows.find(({ role }) => role.role === difference);
  const { marks, byRole, unmatched } = traceMarks(
    display.rows,
    pricingPipeline(definition),
    current,
    selection?.trace === current ? selection.role : undefined,
  );
  const edit = (next: Workflow, message = "") => {
    setAnnouncement(message);
    onChange(next);
  };
  const rename = (node: Step, label: string) =>
    edit({
      ...spec,
      nodes: spec.nodes.map((item) =>
        item.id === node.id ? { ...item, label } : item,
      ),
    });
  const toggle = (role: string, label: string, add: boolean) => {
    const next = withOptional(
      definition,
      spec,
      add ? [...present, role] : present.filter((name) => name !== role),
      removed.current,
    );
    if (next) edit(next, `${add ? "Added" : "Removed"} ${label}.`);
  };

  return (
    <section
      className="pricing-cases type-builder"
      aria-labelledby="type-builder-title"
    >
      <h3 id="type-builder-title">{definition.label} blocks</h3>
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </div>
      <p className="pricing-meta">
        Built from the {definition.label} type. Name the workflow and its
        blocks, choose optional steps and map each field to its source. Studio
        checks these changes against the certified type.
      </p>
      <div className="type-builder-fields">
        <Field label="Workflow name" htmlFor="type-workflow-name">
          <Input
            id="type-workflow-name"
            value={spec.name}
            maxLength={80}
            disabled={!open}
            onChange={(event) => edit({ ...spec, name: event.target.value })}
          />
        </Field>
        <Field
          label="Description (optional)"
          htmlFor="type-workflow-description"
        >
          <Textarea
            id="type-workflow-description"
            className="resize-none"
            rows={2}
            maxLength={400}
            value={spec.description}
            disabled={!open}
            onChange={(event) =>
              edit({ ...spec, description: event.target.value })
            }
          />
        </Field>
      </div>
      <TypePicture
        picture={typePicture(
          display.definition,
          display.drawing,
          placed.byNode,
          issues?.length === 0,
        )}
        steps={new Map(display.drawing.nodes.map((node) => [node.id, node]))}
        marks={marks}
        absentLabel={first && !first.node ? roleLabel(first.role) : undefined}
        listId="type-blocks-list"
      />
      <TypeTrace
        trace={current}
        marks={byRole}
        unmatched={unmatched}
        onSelect={(role) => setSelection({ role, trace: current })}
        onClear={onClearTrace}
      />
      <ol
        id="type-blocks-list"
        className="type-blocks"
        role="list"
        aria-label={`${definition.label} blocks`}
      >
        {display.rows.map(({ role, node }) => {
          const mark = byRole.get(role.role);
          const fixed = role.node === "@in-flight";
          const label = roleLabel(role);
          const change = changes.get(role.role);
          const problems = node
            ? (placed.byNode.get(node.id) ?? [])
            : (placed.byMissingRole.get(role.role) ?? []);
          const problemsId = `type-block-${role.role}-problems`;
          const requiredMissing = !node && role.required;
          const repair = `Add ${label} to restore the required block.`;
          return (
            <li
              key={role.role}
              className="type-block"
              id={`type-row-${role.role}`}
              tabIndex={-1}
              data-role={role.role}
              data-trace-status={mark?.status}
              aria-current={difference === role.role ? "step" : undefined}
              data-first-difference={difference === role.role || undefined}
              data-highlighted={mark?.selected || undefined}
              aria-label={label}
            >
              <div className="type-block-heading">
                <h4>{label}</h4>
                {difference === role.role && <strong>First differing step</strong>}
                <Badge variant="outline">
                  {fixed
                    ? "Fixed check"
                    : role.required
                      ? "Required"
                      : "Optional"}
                </Badge>
                {mark && traceWords(mark) && <span>{traceWords(mark)}</span>}
                {mark?.selected && <span>Highlighted</span>}
              </div>
              <p className="pricing-meta">{role.detail}</p>
              {node?.guideline_operation && node.logic && (
                <p className="pricing-meta">
                  Checks each pricing line against the pinned guideline table,
                  version {node.logic.version}.
                </p>
              )}
              {!fixed &&
                (node ? (
                  <Field
                    label="Block name"
                    htmlFor={`type-block-${role.role}-name`}
                  >
                    <Input
                      id={`type-block-${role.role}-name`}
                      value={node.label}
                      maxLength={80}
                      disabled={!open}
                      aria-describedby={
                        problems.length ? problemsId : undefined
                      }
                      aria-invalid={problems.length > 0}
                      onChange={(event) => rename(node, event.target.value)}
                    />
                  </Field>
                ) : (
                  <p className="pricing-meta">
                    This draft has no {label} block.
                  </p>
                ))}
              <Problems id={problemsId} issues={problems} />
              {requiredMissing && !problems.length && (
                <p id={problemsId} className="pricing-meta">
                  {repair}
                </p>
              )}
              {node && !fixed && (
                <TypeBlockConnections
                  spec={spec}
                  node={node}
                  label={label}
                  editable={open}
                  busy={busy}
                  onChange={edit}
                />
              )}
              {node && !fixed && (
                <TypeBlockFields
                  definition={definition}
                  spec={spec}
                  node={node}
                  label={label}
                  outputs={outputs}
                  editable={open}
                  busy={busy}
                  onChange={edit}
                />
              )}
              {!fixed && !change && editable && (
                <div className="pricing-actions">
                  {node ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={busy}
                      onClick={() =>
                        edit(
                          removeBlock(spec, node.id, {
                            role,
                            removed: removed.current,
                          }),
                          role.required
                            ? `Removed ${label}. ${repair}`
                            : `Removed ${label}.`,
                        )
                      }
                    >
                      <Minus aria-hidden /> Remove {label}
                    </Button>
                  ) : (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={busy}
                      aria-describedby={
                        problems.length || requiredMissing
                          ? problemsId
                          : undefined
                      }
                      onClick={() => {
                        const next = addRoleBlock(
                          definition,
                          spec,
                          role.role,
                          removed.current,
                        );
                        if (next)
                          edit(
                            next,
                            `${role.required ? "Restored" : "Added"} ${label}.`,
                          );
                      }}
                    >
                      <Plus aria-hidden /> Add {label}
                    </Button>
                  )}
                </div>
              )}
              {change && editable && (
                <div className="pricing-actions">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busy || !change.allowed}
                    aria-describedby={
                      change.allowed
                        ? undefined
                        : `type-block-${role.role}-fixed`
                    }
                    onClick={() => toggle(role.role, label, !change.present)}
                  >
                    {change.present ? (
                      <Minus aria-hidden />
                    ) : (
                      <Plus aria-hidden />
                    )}{" "}
                    {change.present ? `Remove ${label}` : `Add ${label}`}
                  </Button>
                  {!change.allowed && (
                    <p
                      id={`type-block-${role.role}-fixed`}
                      className="pricing-meta"
                    >
                      {change.present
                        ? `The ${definition.label} type does not accept this draft without the ${label} block.`
                        : `The ${definition.label} type does not accept this draft with the ${label} block.`}
                    </p>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ol>
      {blocks.others.length > 0 && (
        <section aria-labelledby="type-other-blocks">
          <h4 id="type-other-blocks">Blocks that are not part of this type</h4>
          <ul className="type-blocks" role="list">
            {blocks.others.map((node) => (
              <li key={node.id} className="type-block" aria-label={node.label}>
                <h4>{node.label}</h4>
                <Problems
                  id={`type-other-${node.id}-problems`}
                  issues={placed.byNode.get(node.id) ?? []}
                />
              </li>
            ))}
          </ul>
        </section>
      )}
      <div role="status" aria-live={missingRequiredBlock ? "off" : "polite"}>
        {shown.state === "failed" ? (
          <p className="pricing-error">{shown.message}</p>
        ) : issues === null ? (
          <p className="pricing-meta">Checking the draft…</p>
        ) : issues.length === 0 ? (
          <p className="pricing-ready">
            The server found no problems with this draft.
          </p>
        ) : (
          <p className="pricing-meta">
            The server found {issues.length}{" "}
            {issues.length === 1 ? "problem" : "problems"} with this draft.
          </p>
        )}
      </div>
      {placed.general.length > 0 && (
        <section aria-labelledby="type-general-problems">
          <h4 id="type-general-problems">Problems with this workflow</h4>
          <Problems id="type-general-problem-list" issues={placed.general} />
        </section>
      )}
      {editable && (
        <div className="pricing-actions">
          <Button
            type="button"
            className="aria-disabled:opacity-50"
            aria-disabled={busy || !dirty}
            aria-busy={busy}
            onClick={() => {
              if (!busy && dirty) onSave();
            }}
          >
            <Save aria-hidden /> Save draft
          </Button>
          {dirty && (
            <p className="pricing-meta">
              Save the draft to run its example cases.
            </p>
          )}
        </div>
      )}
    </section>
  );
}
