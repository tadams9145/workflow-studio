import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { Workflow } from "./types";
import { newWorkflow, validWorkflowId } from "./workflow-authoring";
import type { WorkflowType } from "./workflow-types";
import { optionalRoles, roleLabel, startingOptional } from "./type-builder";
import type { Refusal } from "./type-refusals";
import { GuideHint } from "./GuideLinks";

export function NewWorkflowDialog({
  open,
  busy,
  error,
  onOpenChange,
  onCreate,
  onCreatePricing,
  allowBlank = true,
  restoreFocus,
  types = [],
  onCreateTyped,
  refusal = null,
}: {
  open: boolean;
  busy: boolean;
  error: string;
  onOpenChange: (open: boolean) => void;
  onCreate: (spec: Workflow) => void;
  /** When given, the analyst may start the pricing review on an empty canvas. */
  onCreatePricing?: () => void;
  /** False for a person who may not start a blank workflow, whatever else is offered. */
  allowBlank?: boolean;
  restoreFocus: () => void;
  /** The other certified types this person may start, each created through the server. */
  types?: readonly WorkflowType[];
  onCreateTyped?: (
    type: WorkflowType,
    body: { id: string; name: string; optional: string[] },
  ) => void;
  /** The server's refusal of the last typed draft, shown beside the field it concerns. */
  refusal?: Refusal | null;
}) {
  const [name, setName] = useState("");
  const [id, setId] = useState("");
  const [description, setDescription] = useState("");
  const [type, setType] = useState<string>("blank");
  const [invalid, setInvalid] = useState<"name" | "id" | null>(null);
  const [optional, setOptional] = useState<string[]>([]);
  const nameRef = useRef<HTMLInputElement>(null);
  const idRef = useRef<HTMLInputElement>(null);
  // One choice per offered type version: two versions of one type, such as pricing review
  // versions 2 and 3, are two choices.
  const choiceOf = (item: { definition: { id: string; version: number } }) =>
    `type:${item.definition.id}@${item.definition.version}`;
  const offeredTypes = onCreateTyped ? types : [];
  const anyCertified = !!onCreatePricing || offeredTypes.length > 0;
  const certifiedOnly = !allowBlank && anyCertified;
  // A person who builds certified types only starts on the first one offered.
  const chosen =
    certifiedOnly && type === "blank"
      ? onCreatePricing
        ? "pricing"
        : offeredTypes[0]
          ? choiceOf(offeredTypes[0])
          : "type:"
      : type;
  const pricing = !!onCreatePricing && chosen === "pricing";
  const typed = offeredTypes.find((item) => choiceOf(item) === chosen);
  const reserved = typed?.definition.workflow_id ?? null;
  // Nothing can be started when neither a blank workflow nor a certified type is offered.
  const nothingOffered = !allowBlank && !anyCertified;
  const told = (field: Refusal["field"]) =>
    typed && refusal && refusal.field === field ? refusal.message : "";
  const choose = (next: string) => {
    setType(next);
    setInvalid(null);
    const item = offeredTypes.find((t) => choiceOf(t) === next);
    setOptional(item ? startingOptional(item.definition) : []);
  };
  useEffect(() => {
    if (!open) {
      setName("");
      setId("");
      setDescription("");
      setType("blank");
      setInvalid(null);
      setOptional([]);
    }
  }, [open]);
  useEffect(() => {
    // The first type offered to a person who builds certified types only starts selected.
    if (open && certifiedOnly && !onCreatePricing && typed && !optional.length)
      setOptional(startingOptional(typed.definition));
    // Only when the dialog opens or the offered types arrive.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, typed?.definition.id, typed?.definition.version]);
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!busy) onOpenChange(next);
      }}
    >
      <DialogContent
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          restoreFocus();
        }}
      >
        <DialogHeader>
          <DialogTitle>New workflow</DialogTitle>
          <DialogDescription>
            {certifiedOnly
              ? "Your role can build certified workflow types only."
              : nothingOffered
                ? "Your role cannot start a workflow."
                : "Create a local draft with a Save result step. Add inputs and connect steps before publishing."}
          </DialogDescription>
          {!nothingOffered && <GuideHint guide="analyst" />}
        </DialogHeader>
        <form
          noValidate
          className="workflow-input-form"
          aria-busy={busy}
          onSubmit={(event) => {
            event.preventDefault();
            if (busy || nothingOffered) return;
            if (pricing) {
              setInvalid(null);
              onCreatePricing?.();
            } else if (typed) {
              const workflowId = reserved ?? id;
              if (!name.trim()) {
                setInvalid("name");
                nameRef.current?.focus();
              } else if (!validWorkflowId(workflowId)) {
                setInvalid("id");
                idRef.current?.focus();
              } else {
                setInvalid(null);
                onCreateTyped?.(typed, {
                  id: workflowId,
                  name: name.trim(),
                  optional,
                });
              }
            } else if (!name.trim()) {
              setInvalid("name");
              nameRef.current?.focus();
            } else if (!validWorkflowId(id)) {
              setInvalid("id");
              idRef.current?.focus();
            } else {
              setInvalid(null);
              onCreate(newWorkflow(id, name.trim(), description.trim()));
            }
          }}
        >
          {anyCertified && (
            <fieldset
              className="workflow-type-choice"
              disabled={busy}
              aria-describedby={told("type") ? "new-workflow-type-error" : undefined}
            >
              <legend className="field-label">Workflow type</legend>
              {allowBlank && (
                <label>
                  <input
                    type="radio"
                    name="new-workflow-type"
                    value="blank"
                    checked={type === "blank"}
                    onChange={() => setType("blank")}
                  />{" "}
                  Blank workflow
                </label>
              )}
              {onCreatePricing && (
                <>
                  <label>
                    <input
                      type="radio"
                      name="new-workflow-type"
                      value="pricing"
                      checked={pricing}
                      aria-describedby="new-workflow-pricing-help"
                      onChange={() => choose("pricing")}
                    />{" "}
                    Pricing change review
                  </label>
                  <p id="new-workflow-pricing-help" className="field-hint">
                    Starts an empty canvas. The name, inputs and example request
                    come from the pricing review blueprint.
                  </p>
                </>
              )}
              {offeredTypes.map((item) => {
                const value = choiceOf(item);
                const help = `new-workflow-type-${item.definition.id}-${item.definition.version}-help`;
                return (
                  <div key={value}>
                    <label>
                      <input
                        type="radio"
                        name="new-workflow-type"
                        value={value}
                        checked={chosen === value}
                        aria-describedby={
                          item.definition.description ? help : undefined
                        }
                        onChange={() => choose(value)}
                      />{" "}
                      {item.definition.label}
                    </label>
                    {item.definition.description && (
                      <p id={help} className="field-hint">
                        {item.definition.description}
                      </p>
                    )}
                  </div>
                );
              })}
              {told("type") && (
                <p id="new-workflow-type-error" role="alert" className="inline-error">
                  {told("type")}
                </p>
              )}
            </fieldset>
          )}
          {typed && (
            <>
              <Field label="Workflow name" htmlFor="new-workflow-name">
                <Input
                  id="new-workflow-name"
                  ref={nameRef}
                  value={name}
                  maxLength={80}
                  required
                  readOnly={busy}
                  aria-invalid={invalid === "name"}
                  aria-describedby={
                    invalid === "name" ? "new-workflow-error" : undefined
                  }
                  onChange={(event) => {
                    setName(event.target.value);
                    setInvalid(null);
                  }}
                />
              </Field>
              <Field label="Workflow ID" htmlFor="new-workflow-id">
                <Input
                  id="new-workflow-id"
                  ref={idRef}
                  value={reserved ?? id}
                  maxLength={64}
                  required
                  readOnly={busy || reserved !== null}
                  spellCheck={false}
                  autoComplete="off"
                  aria-invalid={invalid === "id" || !!told("id")}
                  aria-describedby={[
                    "new-workflow-id-help",
                    invalid === "id" ? "new-workflow-error" : "",
                    told("id") ? "new-workflow-id-error" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  onChange={(event) => {
                    setId(event.target.value);
                    setInvalid(null);
                  }}
                />
                <p id="new-workflow-id-help" className="field-hint">
                  {reserved !== null
                    ? `${typed.definition.label} uses this workflow ID only.`
                    : "Start with a lowercase letter. Use lowercase letters, digits, hyphens, underscores or periods."}
                </p>
                {told("id") && (
                  <p id="new-workflow-id-error" role="alert" className="inline-error">
                    {told("id")}
                  </p>
                )}
              </Field>
              {optionalRoles(typed.definition).length > 0 && (
                <fieldset
                  className="workflow-type-choice"
                  disabled={busy}
                  aria-describedby={
                    told("optional") ? "new-workflow-optional-error" : undefined
                  }
                >
                  <legend className="field-label">Optional blocks</legend>
                  {optionalRoles(typed.definition).map((role) => (
                    <div key={role.role}>
                      <label>
                        <input
                          type="checkbox"
                          checked={optional.includes(role.role)}
                          aria-describedby={`new-workflow-role-${role.role}-help`}
                          onChange={(event) =>
                            setOptional((all) =>
                              event.target.checked
                                ? [...all.filter((r) => r !== role.role), role.role]
                                : all.filter((r) => r !== role.role),
                            )
                          }
                        />{" "}
                        {roleLabel(role)}
                      </label>
                      <p
                        id={`new-workflow-role-${role.role}-help`}
                        className="field-hint"
                      >
                        {role.detail}
                      </p>
                    </div>
                  ))}
                  {told("optional") && (
                    <p
                      id="new-workflow-optional-error"
                      role="alert"
                      className="inline-error"
                    >
                      {told("optional")}
                    </p>
                  )}
                </fieldset>
              )}
            </>
          )}
          {!pricing && !typed && !nothingOffered && (
            <>
              <Field label="Workflow name" htmlFor="new-workflow-name">
                <Input
                  id="new-workflow-name"
                  ref={nameRef}
                  value={name}
                  maxLength={80}
                  required
                  readOnly={busy}
                  aria-invalid={invalid === "name"}
                  aria-describedby={
                    invalid === "name" ? "new-workflow-error" : undefined
                  }
                  onChange={(event) => {
                    setName(event.target.value);
                    setInvalid(null);
                  }}
                />
              </Field>
              <Field label="Workflow ID" htmlFor="new-workflow-id">
                <Input
                  id="new-workflow-id"
                  ref={idRef}
                  value={id}
                  maxLength={64}
                  required
                  readOnly={busy}
                  spellCheck={false}
                  autoComplete="off"
                  aria-invalid={invalid === "id"}
                  aria-describedby={`new-workflow-id-help${invalid === "id" ? " new-workflow-error" : ""}`}
                  onChange={(event) => {
                    setId(event.target.value);
                    setInvalid(null);
                  }}
                />
                <p id="new-workflow-id-help" className="field-hint">
                  Start with a lowercase letter. Use lowercase letters, digits,
                  hyphens, underscores or periods.
                </p>
              </Field>
              <Field
                label="Description (optional)"
                htmlFor="new-workflow-description"
              >
                <Textarea
                  id="new-workflow-description"
                  className="resize-none"
                  rows={3}
                  maxLength={400}
                  value={description}
                  readOnly={busy}
                  onChange={(event) => setDescription(event.target.value)}
                />
              </Field>
            </>
          )}
          {(invalid ||
            (typed ? refusal && !refusal.field : error)) && (
            <p id="new-workflow-error" role="alert" className="inline-error">
              {invalid === "name"
                ? "Enter a workflow name."
                : invalid === "id"
                  ? "Enter a workflow ID in the format shown above."
                  : typed
                    ? refusal?.message
                    : error}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={() => onOpenChange(false)}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={busy || nothingOffered}
              aria-busy={busy}
            >
              {pricing ? "Open pricing canvas" : "Create draft"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
