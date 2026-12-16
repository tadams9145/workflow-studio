import type { ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { inRecordedRank, rankedCell, rankedColumns } from "./ranked-list";
import type { JsonValue } from "./types";

/**
 * A list the rule recorded with ranks, as a table in that recorded rank order, with the
 * exact value as recorded one click away.
 */
function RankedValue({ label, value }: { label: string; value: JsonValue }) {
  const rows = inRecordedRank(value);
  if (!rows) return null;
  const columns = rankedColumns(rows);
  return (
    <>
      <div
        className="ranked-list-scroll"
        tabIndex={0}
        role="group"
        aria-label={`${label} ranked table, scrolls sideways`}
      >
        <table
          className="ranked-list"
          aria-label={`${label} in the rank the rule recorded`}
        >
          <thead>
            <tr>
              {columns.map((column) => (
                <th key={column} scope="col">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.rank}>
                {columns.map((column) => (
                  <td key={column}>{rankedCell(row[column])}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <details className="review-evidence">
        <summary>Exact value as recorded</summary>
        <pre
          className="code-block"
          tabIndex={0}
          aria-label={`${label} exact value`}
        >
          {JSON.stringify(value, null, 2)}
        </pre>
      </details>
    </>
  );
}

export function ReviewPacketField({
  label,
  origin,
  value,
  children,
}: {
  label: string;
  origin: string;
  value: JsonValue;
  children?: ReactNode;
}) {
  return (
    <div className="result-field">
      <div>
        <strong>{label}</strong>
        <Badge variant="secondary">{origin}</Badge>
      </div>
      {inRecordedRank(value) ? (
        <RankedValue label={label} value={value} />
      ) : typeof value === "object" && value !== null ? (
        <pre
          className="code-block"
          tabIndex={0}
          aria-label={`${label} proposed value`}
        >
          {JSON.stringify(value, null, 2)}
        </pre>
      ) : (
        <p>{String(value)}</p>
      )}
      {children}
    </div>
  );
}
