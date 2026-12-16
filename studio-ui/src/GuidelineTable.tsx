import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { LogicDefinition } from "./types";

const columns = [
  "rule_id",
  "left",
  "operator",
  "right",
  "route",
  "finding",
] as const;
const labels = [
  "Rule ID",
  "Left input",
  "Operator",
  "Right value",
  "Route",
  "Finding",
];
const csvLimit = 16 * 1024;
type Row = Record<(typeof columns)[number], string>;

export function guidelineRows(definition?: LogicDefinition): Row[] | undefined {
  return definition?.references?.pricing_guidelines?.rows as Row[] | undefined;
}

export function GuidelineImport({
  definition,
  saved,
  validIdentity,
  onPreview,
}: {
  definition: LogicDefinition;
  saved: boolean;
  validIdentity: boolean;
  onPreview: (
    body: { source: string } | { sample: "baseline" | "revised" },
  ) => void;
}) {
  const rows = guidelineRows(definition);
  const [edited, setEdited] = useState<{ rows?: Row[]; source: string }>();
  const [reading, setReading] = useState(false);
  const [error, setError] = useState("");
  const source =
    edited?.rows === rows && edited
      ? edited.source
      : [
          columns.join(","),
          ...(rows ?? []).map((row) =>
            columns
              .map((key) => '"' + row[key].replaceAll('"', '""') + '"')
              .join(","),
          ),
        ].join("\n");

  async function read(file?: File) {
    if (!file) return;
    setError("");
    if (
      !file.name.toLowerCase().endsWith(".csv") ||
      !file.size ||
      file.size > csvLimit
    ) {
      setError("Choose a nonempty CSV file of at most 16 KiB.");
      return;
    }
    setReading(true);
    try {
      setEdited({
        rows,
        source: new TextDecoder("utf-8", { fatal: true }).decode(
          await file.arrayBuffer(),
        ),
      });
    } catch {
      setError("The file could not be read as UTF-8 CSV.");
    } finally {
      setReading(false);
    }
  }

  return (
    <div className="logic-stack">
      <label className="logic-field">
        <span>Guideline CSV file</span>
        <input
          type="file"
          accept=".csv,text/csv"
          disabled={reading}
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            void read(file);
          }}
        />
      </label>
      <label className="logic-field">
        <span>Guideline CSV text</span>
        <textarea
          className="logic-input"
          rows={7}
          spellCheck={false}
          maxLength={csvLimit}
          value={source}
          onChange={(event) => setEdited({ rows, source: event.target.value })}
        />
      </label>
      {error && (
        <p role="alert" className="inline-error">
          {error}
        </p>
      )}
      <div className="logic-controls">
        <Button
          type="button"
          variant="outline"
          disabled={!validIdentity || reading || !source.trim()}
          onClick={() => onPreview({ source })}
        >
          Preview CSV
        </Button>
        <Button
          type="button"
          variant="ghost"
          disabled={!validIdentity || reading}
          onClick={() => onPreview({ sample: saved ? "revised" : "baseline" })}
        >
          {saved ? "Load revised synthetic table" : "Load synthetic table"}
        </Button>
      </div>
      {rows && <GuidelineRows rows={rows} />}
    </div>
  );
}

export function GuidelineRows({ rows }: { rows: Row[] }) {
  return (
    <div className="logic-card overflow-x-auto">
      <table className="w-full text-left">
        <caption className="text-left">Guideline rows</caption>
        <thead>
          <tr>
            {labels.map((label) => (
              <th key={label} scope="col">
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.rule_id} className="align-top">
              <th scope="row" className="p-1">
                {row.rule_id}
              </th>
              {columns.slice(1).map((column) => (
                <td key={column} className="p-1">
                  {row[column]}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function GuidelineDifferences({
  candidate,
  previous,
  version,
}: {
  candidate: Row[];
  previous: Row[];
  version: number;
}) {
  const before = new Map(previous.map((row) => [row.rule_id, row]));
  const after = new Map(candidate.map((row) => [row.rule_id, row]));
  const changes = [...new Set([...before.keys(), ...after.keys()])]
    .sort()
    .flatMap((id) => {
      const old = before.get(id);
      const next = after.get(id);
      const fields = columns
        .slice(1)
        .filter((field) => old?.[field] !== next?.[field]);
      return fields.length ? [{ id, old, next, fields }] : [];
    });
  return (
    <section className="logic-card" aria-label="Guideline differences">
      <h4>Guideline differences from version {version}</h4>
      {changes.length ? (
        <ul className="logic-value-list">
          {changes.map(({ id, old, next, fields }) => (
            <li key={id}>
              <strong>
                {old ? (next ? "Changed" : "Removed") : "Added"} {id}
              </strong>
              <dl>
                {fields.map((field) => (
                  <div key={field}>
                    <dt>{labels[columns.indexOf(field)]}</dt>
                    <dd>
                      {old && <span>Before: {old[field]} </span>}
                      {next && <span>After: {next[field]}</span>}
                    </dd>
                  </div>
                ))}
              </dl>
            </li>
          ))}
        </ul>
      ) : (
        <p>No guideline rows changed.</p>
      )}
    </section>
  );
}
