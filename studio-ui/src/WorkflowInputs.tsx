import type { InputEdits } from "./common/draft-recovery";
import { useEffect, useId, useRef, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Choice, Field } from "@/components/ui/field";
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
import type { FieldSpec, Workflow } from "./types";
import {
  checkExample,
  formatAuthoringJson,
  inputTypes,
  missingInputMappings,
  parseAuthoringJson,
  parseInputFields,
} from "./workflow-authoring";

const schemaHelp =
  "Use an array of field declarations with name and type. Objects use properties, arrays use items, and scalars can use enum or format.";
type Row = { key: number; field: FieldSpec };
type InputError = { section: "fields" | "schema" | "example"; message: string };

export function WorkflowInputs({
  spec,
  open,
  disabled,
  onOpenChange,
  onApply,
  onPendingChange,
  initialEdits,
  onEditsChange,
  restoreFocus,
}: {
  spec: Workflow;
  open: boolean;
  disabled: boolean;
  onOpenChange: (open: boolean) => void;
  onApply: (fields: FieldSpec[], example: Workflow["example_input"]) => void;
  onPendingChange: (pending: boolean) => void;
  initialEdits: InputEdits | null;
  onEditsChange: (edits: InputEdits | null) => void;
  restoreFocus: () => void;
}) {
  const id = useId();
  const rowKey = useRef(initialEdits?.fields.length ?? spec.inputs.length);
  const [rows, setRows] = useState<Row[]>(() =>
    (initialEdits?.fields ?? spec.inputs).map((field, key) => ({ field, key })),
  );
  const [example, setExample] = useState(
    () => initialEdits?.example ?? formatAuthoringJson(spec.example_input),
  );
  const [schemaText, setSchemaText] = useState(initialEdits?.schema ?? null);
  const [advanced, setAdvanced] = useState(initialEdits?.schema != null);
  const [error, setError] = useState<InputError | null>(null);
  const [conflicts, setConflicts] = useState<string[]>([]);
  const [pending, setPending] = useState(!!initialEdits);
  const [focusRow, setFocusRow] = useState<number | null>(null);
  const fieldsHeading = useRef<HTMLHeadingElement>(null);
  const schemaRef = useRef<HTMLTextAreaElement>(null);
  const exampleRef = useRef<HTMLTextAreaElement>(null);
  const addRef = useRef<HTMLButtonElement>(null);
  const rowRefs = useRef(new Map<number, HTMLInputElement>());
  const fields = rows.map(({ field }) => field);
  const schemaValue = schemaText ?? formatAuthoringJson(fields);

  useEffect(() => {
    if (focusRow !== null) {
      if (focusRow < 0) addRef.current?.focus();
      else rowRefs.current.get(focusRow)?.focus();
      setFocusRow(null);
    }
  }, [focusRow]);
  useEffect(() => {
    if (pending) return;
    setRows(spec.inputs.map((field, key) => ({ field, key })));
    rowKey.current = spec.inputs.length;
    setExample(formatAuthoringJson(spec.example_input));
    setSchemaText(null);
  }, [spec.inputs, spec.example_input, pending]);

  useEffect(() => {
    onEditsChange(
      pending
        ? {
            fields: rows.map(({ field }) => field),
            example,
            schema: schemaText,
          }
        : null,
    );
  }, [rows, example, schemaText, pending, onEditsChange]);

  const edited = () => {
    setPending(true);
    onPendingChange(true);
    setError(null);
    setConflicts([]);
  };
  const reset = () => {
    setPending(false);
    onPendingChange(false);
    setError(null);
    setConflicts([]);
    setAdvanced(false);
    onOpenChange(false);
  };
  const changeField = (key: number, update: Partial<FieldSpec>) => {
    edited();
    setRows((current) =>
      current.map((row) =>
        row.key === key ? { ...row, field: { ...row.field, ...update } } : row,
      ),
    );
  };
  const fail = (section: InputError["section"], failure: unknown) => {
    setError({
      section,
      message:
        failure instanceof Error
          ? failure.message
          : "Check the workflow inputs.",
    });
    if (section === "schema") {
      setAdvanced(true);
      requestAnimationFrame(() => schemaRef.current?.focus());
    } else if (section === "example") exampleRef.current?.focus();
    else fieldsHeading.current?.focus();
  };
  const parseSchemaText = () =>
    parseInputFields(
      parseAuthoringJson(
        schemaValue,
        "Enter valid schema JSON with unique keys.",
      ),
    );
  const apply = () => {
    if (disabled || !pending) return;
    let nextFields: FieldSpec[];
    try {
      nextFields =
        schemaText === null ? parseInputFields(fields) : parseSchemaText();
    } catch (failure) {
      fail(schemaText === null ? "fields" : "schema", failure);
      return;
    }
    const missing = missingInputMappings(spec, nextFields);
    if (missing.length) {
      setConflicts(missing);
      fail(
        "fields",
        new Error(
          "These mappings need another source. Close this editor to update them in Builder, then apply your input changes.",
        ),
      );
      return;
    }
    let nextExample: Workflow["example_input"];
    try {
      nextExample = checkExample(nextFields, example);
    } catch (failure) {
      fail("example", failure);
      return;
    }
    onApply(nextFields, nextExample);
    reset();
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="workflow-input-dialog"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          restoreFocus();
        }}
      >
        <DialogHeader>
          <DialogTitle>Edit workflow inputs</DialogTitle>
          <DialogDescription>
            Define the fields callers provide and an example for Test run. Apply
            adds these changes to the draft for saving.
          </DialogDescription>
        </DialogHeader>
        <form
          className="workflow-input-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            apply();
          }}
        >
          <h3
            ref={fieldsHeading}
            tabIndex={-1}
            className="contract-card-heading"
            aria-describedby={
              error?.section === "fields" ? `${id}-error` : undefined
            }
          >
            Input fields
          </h3>
          {schemaText !== null && (
            <p className="section-description">
              Load schema JSON into the form to continue editing fields here.
            </p>
          )}
          {rows.length === 0 && (
            <p className="section-description">
              This workflow accepts no inputs.
            </p>
          )}
          {rows.map(({ key, field }, index) => (
            <div className="workflow-input-row" key={key}>
              <Field label="Field name" htmlFor={`${id}-name-${key}`}>
                <Input
                  id={`${id}-name-${key}`}
                  aria-label={`Input ${index + 1} name`}
                  value={field.name}
                  maxLength={64}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={disabled || schemaText !== null}
                  ref={(node) => {
                    if (node) rowRefs.current.set(key, node);
                    else rowRefs.current.delete(key);
                  }}
                  onChange={(event) =>
                    changeField(key, { name: event.target.value })
                  }
                />
              </Field>
              <Field label="Type">
                <Choice
                  label={`Input ${index + 1} type`}
                  value={field.type}
                  disabled={disabled || schemaText !== null}
                  items={inputTypes.map((type) => ({
                    value: type,
                    label: type[0].toUpperCase() + type.slice(1),
                  }))}
                  onChange={(type) => {
                    const next = type as FieldSpec["type"];
                    changeField(key, {
                      type: next,
                      properties: [],
                      items: next === "array" ? { type: "string" } : null,
                      enum: [],
                      format: null,
                      max_items: 50,
                    });
                  }}
                />
              </Field>
              <label className="workflow-input-required">
                <input
                  type="checkbox"
                  checked={field.required !== false}
                  disabled={disabled || schemaText !== null}
                  onChange={(event) =>
                    changeField(key, { required: event.target.checked })
                  }
                />{" "}
                Required
              </label>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={disabled || schemaText !== null}
                aria-label={`Remove input ${field.name || index + 1}`}
                onClick={() => {
                  edited();
                  setFocusRow(
                    rows[index + 1]?.key ?? rows[index - 1]?.key ?? -1,
                  );
                  setRows(rows.filter((row) => row.key !== key));
                }}
              >
                <Trash2 size={15} aria-hidden="true" />
              </Button>
            </div>
          ))}
          <Button
            type="button"
            size="sm"
            variant="outline"
            ref={addRef}
            disabled={disabled || schemaText !== null || rows.length >= 12}
            onClick={() => {
              edited();
              const key = rowKey.current++;
              setRows([...rows, { key, field: { name: "", type: "string" } }]);
              setFocusRow(key);
            }}
          >
            <Plus size={15} aria-hidden="true" /> Add input
          </Button>
          <div className="workflow-input-advanced">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              aria-expanded={advanced}
              aria-controls={`${id}-schema-panel`}
              onClick={() => setAdvanced(!advanced)}
            >
              Advanced schema JSON
            </Button>
            <div id={`${id}-schema-panel`} hidden={!advanced}>
              <Field label="Input schema JSON" htmlFor={`${id}-schema`}>
                <p id={`${id}-schema-help`} className="field-hint">
                  {schemaHelp}
                </p>
                <Textarea
                  id={`${id}-schema`}
                  ref={schemaRef}
                  className="workflow-authoring-json resize-none"
                  rows={8}
                  spellCheck={false}
                  value={schemaValue}
                  readOnly={disabled}
                  aria-invalid={error?.section === "schema"}
                  aria-describedby={`${id}-schema-help${error?.section === "schema" ? ` ${id}-error` : ""}`}
                  onChange={(event) => {
                    edited();
                    setSchemaText(event.target.value);
                  }}
                />
              </Field>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={disabled || schemaText === null}
                onClick={() => {
                  try {
                    const next = parseSchemaText();
                    setRows(
                      next.map((field) => ({ key: rowKey.current++, field })),
                    );
                    setSchemaText(null);
                    setError(null);
                    setConflicts([]);
                    fieldsHeading.current?.focus();
                  } catch (failure) {
                    fail("schema", failure);
                  }
                }}
              >
                Load into fields
              </Button>
            </div>
          </div>
          <Field label="Example inputs JSON" htmlFor={`${id}-example`}>
            <Textarea
              id={`${id}-example`}
              ref={exampleRef}
              className="workflow-authoring-json resize-none"
              rows={6}
              spellCheck={false}
              value={example}
              readOnly={disabled}
              aria-invalid={error?.section === "example"}
              aria-describedby={
                error?.section === "example" ? `${id}-error` : undefined
              }
              onChange={(event) => {
                edited();
                setExample(event.target.value);
              }}
            />
          </Field>
          {error && (
            <div id={`${id}-error`} className="inline-error" role="alert">
              <p>{error.message}</p>
              {conflicts.length > 0 && (
                <ul className="workflow-input-conflicts">
                  {conflicts.map((conflict, index) => (
                    <li key={index}>{conflict}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <DialogFooter>
            {pending && (
              <Button type="button" variant="ghost" onClick={reset}>
                Discard input edits
              </Button>
            )}
            <Button
              type="button"
              variant="outline"
              onClick={() => onOpenChange(false)}
            >
              {pending ? "Keep editing later" : "Close editor"}
            </Button>
            <Button type="submit" disabled={!pending || disabled}>
              Apply inputs
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
