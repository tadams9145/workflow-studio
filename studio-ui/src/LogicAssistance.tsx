import { useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Field } from "@/components/ui/field";
import { LogicSelect, LogicText } from "./LogicFields";
import { LogicBatchResults, LogicIssues } from "./LogicExamples";
import {
  changedFormulas,
  focusAfterRemoval,
  logicAccessDenied,
  newLogicId,
  sameLogicValue,
  type LogicApi,
  type LogicBatch,
  type LogicIssue,
} from "./custom-logic";
import type { LogicDefinition } from "./types";

type Format = "csv_table" | "json_table" | "spreadsheet_formula";
type Mapping = { id: string; source: string; destination: string };
type Proposal = {
  base_digest: string;
  source_digest: string;
  status: "ready" | "needs_mapping" | "unsupported" | "conflict";
  diagnostics: LogicIssue[];
  questions: string[];
  proposal: LogicDefinition | null;
  summary: string;
  provider: string | null;
};
type Preview = Omit<LogicBatch, "revision" | "digest" | "evaluator">;

function MappingRows({
  label,
  sourceLabel,
  destinations,
  rows,
  onChange,
}: {
  label: string;
  sourceLabel: string;
  destinations: string[];
  rows: Mapping[];
  onChange: (next: Mapping[]) => void;
}) {
  const addMapping = useRef<HTMLButtonElement>(null);
  const update = (id: string, change: Partial<Mapping>) =>
    onChange(rows.map((row) => (row.id === id ? { ...row, ...change } : row)));
  return (
    <fieldset className="logic-subgroup">
      <legend>{label}</legend>
      {rows.map((row) => (
        <div className="logic-controls" data-logic-mapping key={row.id}>
          <LogicText
            label={sourceLabel}
            value={row.source}
            onChange={(source) => update(row.id, { source })}
          />
          <LogicSelect
            label="Map to"
            value={row.destination}
            onChange={(destination) => update(row.id, { destination })}
            options={[
              ["", "Choose a field"],
              ...destinations.map((field): [string, string] => [field, field]),
            ]}
          />
          <Button
            variant="ghost"
            size="sm"
            onClick={(event) => {
              focusAfterRemoval(
                event.currentTarget,
                "[data-logic-mapping]",
                addMapping.current,
              );
              onChange(rows.filter((item) => item.id !== row.id));
            }}
          >
            Remove mapping
          </Button>
        </div>
      ))}
      <Button
        ref={addMapping}
        size="sm"
        variant="outline"
        onClick={() =>
          onChange([
            ...rows,
            { id: newLogicId("mapping"), source: "", destination: "" },
          ])
        }
      >
        Add mapping
      </Button>
    </fieldset>
  );
}

export function LogicAssistance({
  api,
  definition,
  onAdopt,
  onDenied,
}: {
  api: LogicApi;
  definition: LogicDefinition;
  onAdopt: (definition: LogicDefinition) => void;
  onDenied: () => void;
}) {
  const sourceId = useId();
  const [format, setFormat] = useState<Format>("csv_table");
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const [conditions, setConditions] = useState<Mapping[]>([]);
  const [outputs, setOutputs] = useState<Mapping[]>([]);
  const [cells, setCells] = useState<Mapping[]>([]);
  const [result, setResult] = useState<{
    definition: LogicDefinition;
    response: Proposal;
  } | null>(null);
  const [tests, setTests] = useState<{
    before: Preview;
    after: Preview;
  } | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const request = useRef(false);
  const fields = [
    ...definition.inputs.map((field) => field.name),
    ...definition.derived.map((entry) => entry.name),
  ];
  const available =
    result && sameLogicValue(result.definition, definition)
      ? result.response
      : null;
  const candidate =
    available?.status === "ready" && available.proposal
      ? { ...available.proposal, cases: definition.cases }
      : null;
  const changes = candidate ? changedFormulas(definition, candidate) : [];

  function modify(apply: () => void) {
    apply();
    setResult(null);
    setTests(null);
    setError("");
  }
  async function action(label: string, apply: () => Promise<void>) {
    if (request.current) return;
    request.current = true;
    setError("");
    setBusy(label);
    try {
      await apply();
    } catch (reason) {
      if (logicAccessDenied(reason)) {
        setResult(null);
        setTests(null);
        onDenied();
      } else
        setError(
          reason instanceof Error
            ? reason.message
            : "The proposal request failed.",
        );
    } finally {
      request.current = false;
      setBusy("");
    }
  }
  function toMap(rows: Mapping[]) {
    const names = rows.map((row) => row.source.trim());
    if (
      names.some((name) => !name) ||
      new Set(names).size !== names.length ||
      rows.some((row) => !row.destination)
    )
      throw new Error("Complete each mapping and use each source once.");
    return Object.fromEntries(
      rows.map((row, index) => [names[index], row.destination]),
    );
  }
  const generate = () =>
    void action("Preparing proposal", async () => {
      setResult(null);
      setTests(null);
      // Rules come from bounded table or formula text only; AI-assisted rule writing is
      // out of Release 1 (PR-05).
      const response = await api<Proposal>("/logic/assistance/import", "POST", {
        definition,
        format,
        source,
        mapping:
          format === "spreadsheet_formula"
            ? { cells: toMap(cells), target }
            : { conditions: toMap(conditions), outputs: toMap(outputs) },
      });
      setResult({ definition, response });
    });

  return (
    <div className="logic-stack">
      <fieldset className="logic-subgroup" disabled={!!busy}>
        <legend>Proposal source</legend>
        <>
          <LogicSelect
            label="Source format"
            value={format}
            onChange={(next) => modify(() => setFormat(next as Format))}
            options={[
              ["csv_table", "CSV table"],
              ["json_table", "JSON table"],
              ["spreadsheet_formula", "Spreadsheet formula"],
            ]}
          />
          <Field
            label={
              format === "spreadsheet_formula"
                ? "Spreadsheet formula"
                : "Table text"
            }
            htmlFor={sourceId}
            hint={
              format === "spreadsheet_formula"
                ? "Map referenced cells to inputs. Excel files, macros and external links are unavailable."
                : "Use a column named id for each row's identifier. Map the remaining columns to conditions and outputs."
            }
          >
            <Textarea
              id={sourceId}
              rows={5}
              value={source}
              onChange={(event) => modify(() => setSource(event.target.value))}
              maxLength={65536}
            />
          </Field>
          {format === "spreadsheet_formula" ? (
            <>
              <MappingRows
                label="Cell mappings"
                sourceLabel="Cell"
                destinations={definition.inputs.map((field) => field.name)}
                rows={cells}
                onChange={(next) => modify(() => setCells(next))}
              />
              <LogicSelect
                label="Replace derived formula"
                value={target}
                options={[
                  ["", "Choose a derived value"],
                  ...definition.derived.map((entry): [string, string] => [
                    entry.name,
                    entry.name,
                  ]),
                ]}
                onChange={(next) => modify(() => setTarget(next))}
              />
            </>
          ) : (
            <>
              <MappingRows
                label="Condition columns"
                sourceLabel="Column"
                destinations={fields}
                rows={conditions}
                onChange={(next) => modify(() => setConditions(next))}
              />
              <MappingRows
                label="Output columns"
                sourceLabel="Column"
                destinations={definition.output_fields.map(
                  (field) => field.name,
                )}
                rows={outputs}
                onChange={(next) => modify(() => setOutputs(next))}
              />
            </>
          )}
        </>
        <Button variant="outline" disabled={!source.trim()} onClick={generate}>
          Preview proposal
        </Button>
      </fieldset>
      {busy && <p role="status">{busy}…</p>}
      {error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
      {result && !available && (
        <p role="status">
          The draft changed. Generate a proposal for the current draft.
        </p>
      )}
      {available && (
        <section className="logic-subgroup" aria-label="Proposal preview">
          <h3>Proposal preview</h3>
          <p role="status">{available.summary}</p>
          <p className="field-hint">
            Source digest <code>{available.source_digest}</code>
          </p>
          <LogicIssues issues={available.diagnostics} />
          {available.questions.length > 0 && (
            <ul className="logic-value-list">
              {available.questions.map((question) => (
                <li key={question}>{question}</li>
              ))}
            </ul>
          )}
          {candidate &&
            (changes.length ? (
              <>
                <div
                  className="logic-table-scroll"
                  tabIndex={0}
                  role="region"
                  aria-label="Proposed formula changes"
                >
                  <table className="logic-comparison">
                    <thead>
                      <tr>
                        <th scope="col">Formula</th>
                        <th scope="col">Current draft</th>
                        <th scope="col">Proposal</th>
                      </tr>
                    </thead>
                    <tbody>
                      {changes.map((change) => (
                        <tr key={change.slot}>
                          <th scope="row">{change.slot}</th>
                          <td>
                            {change.before === undefined ? (
                              "Absent"
                            ) : (
                              <code>{change.before}</code>
                            )}
                          </td>
                          <td>
                            {change.after === undefined ? (
                              "Removed"
                            ) : (
                              <code>{change.after}</code>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="logic-controls">
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!!busy}
                    onClick={() =>
                      void action("Comparing examples", async () => {
                        setTests(null);
                        const before = await api<Preview>(
                          "/logic/assistance/test",
                          "POST",
                          { definition },
                        );
                        const after = await api<Preview>(
                          "/logic/assistance/test",
                          "POST",
                          { definition: candidate },
                        );
                        setTests({ before, after });
                      })
                    }
                  >
                    Compare independent examples
                  </Button>
                  <Button
                    size="sm"
                    disabled={!!busy}
                    onClick={() => onAdopt(candidate)}
                  >
                    Apply proposal to draft
                  </Button>
                </div>
                {tests && (
                  <div className="logic-columns">
                    <LogicBatchResults
                      batch={tests.before}
                      title="Current draft results"
                      qualification
                    />
                    <LogicBatchResults
                      batch={tests.after}
                      title="Proposed rule results"
                      qualification
                    />
                  </div>
                )}
              </>
            ) : (
              <p>No formula changes to apply.</p>
            ))}
        </section>
      )}
    </div>
  );
}
