import { useEffect, useRef, useState } from "react";
import { Minus, Plus, Save } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  builderEditable,
  draftBlocks,
  optionalChanges,
  placeIssues,
  roleLabel,
  shownCheck,
  withOptional,
  type DraftCheck,
} from "./type-builder";
import type { Issue, Step, Workflow } from "./types";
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
 * The builder for a draft of a certified type other than the pricing review. The draft is
 * always one of the type's accepted graphs: the author names the workflow and its blocks and
 * adds or removes an optional block where the type accepts the result. The server checks the
 * draft each time it changes, and its problems are shown beside the block each names.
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
}: {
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
  // The latest answer, with the exact draft it was given for.
  const [check, setCheck] = useState<DraftCheck | null>(null);
  const checks = useRef(0);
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
          if (number === checks.current) setCheck({ spec, issues: result.issues });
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
  const changes = new Map(
    optionalChanges(definition, spec).map((item) => [item.role.role, item]),
  );
  const present = blocks.roles
    .filter((row) => row.node && !row.role.required)
    .map((row) => row.role.role);
  const placed = placeIssues(
    issues ?? [],
    spec.nodes.map((node) => node.id),
  );
  const rename = (node: Step, label: string) =>
    onChange({
      ...spec,
      nodes: spec.nodes.map((item) =>
        item.id === node.id ? { ...item, label } : item,
      ),
    });
  const toggle = (role: string, add: boolean) => {
    const next = withOptional(
      definition,
      spec,
      add ? [...present, role] : present.filter((name) => name !== role),
    );
    if (next) onChange(next);
  };

  return (
    <section
      className="pricing-cases type-builder"
      aria-labelledby="type-builder-title"
    >
      <h3 id="type-builder-title">{definition.label} blocks</h3>
      <p className="pricing-meta">
        Built from the {definition.label} type. Name the workflow and its
        blocks, and choose its optional blocks. Every other setting comes from
        the type.
      </p>
      <div className="type-builder-fields">
        <Field label="Workflow name" htmlFor="type-workflow-name">
          <Input
            id="type-workflow-name"
            value={spec.name}
            maxLength={80}
            disabled={!open}
            onChange={(event) => onChange({ ...spec, name: event.target.value })}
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
              onChange({ ...spec, description: event.target.value })
            }
          />
        </Field>
      </div>
      <ol className="type-blocks" aria-label={`${definition.label} blocks`}>
        {blocks.roles.map(({ role, node }) => {
          const label = roleLabel(role);
          const change = changes.get(role.role);
          const problems = node ? (placed.byNode.get(node.id) ?? []) : [];
          const problemsId = `type-block-${role.role}-problems`;
          return (
            <li
              key={role.role}
              className="type-block"
              data-role={role.role}
              aria-label={label}
            >
              <div className="type-block-heading">
                <h4>{label}</h4>
                <Badge variant="outline">
                  {role.required ? "Required" : "Optional"}
                </Badge>
              </div>
              <p className="pricing-meta">{role.detail}</p>
              {node ? (
                <Field
                  label="Block name"
                  htmlFor={`type-block-${role.role}-name`}
                >
                  <Input
                    id={`type-block-${role.role}-name`}
                    value={node.label}
                    maxLength={80}
                    disabled={!open}
                    aria-describedby={problems.length ? problemsId : undefined}
                    aria-invalid={problems.length > 0}
                    onChange={(event) => rename(node, event.target.value)}
                  />
                </Field>
              ) : (
                <p className="pricing-meta">This draft has no {label} block.</p>
              )}
              <Problems id={problemsId} issues={problems} />
              {change && editable && (
                <div className="pricing-actions">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busy || !change.allowed}
                    aria-describedby={
                      change.allowed ? undefined : `type-block-${role.role}-fixed`
                    }
                    onClick={() => toggle(role.role, !change.present)}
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
          <ul className="type-blocks">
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
      <div role="status" aria-live="polite">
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
          <Button type="button" disabled={busy || !dirty} onClick={onSave}>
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
