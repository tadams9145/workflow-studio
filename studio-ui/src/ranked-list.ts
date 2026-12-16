import type { JsonValue } from "./types";

export type RankedRow = { rank: number } & Record<string, JsonValue>;

const isRecord = (value: JsonValue): value is Record<string, JsonValue> =>
  !!value && typeof value === "object" && !Array.isArray(value);

/**
 * A list whose every entry is a record with a distinct whole-number `rank`, in that recorded
 * rank order, for a person to read; null for any other value. The ranks are the ones the rule
 * recorded and nothing is re-ranked. The value itself is left exactly as it was recorded.
 */
export function inRecordedRank(value: JsonValue): RankedRow[] | null {
  if (!Array.isArray(value) || !value.length) return null;
  const rows: RankedRow[] = [];
  const seen = new Set<number>();
  for (const item of value) {
    if (!isRecord(item)) return null;
    const rank = item.rank;
    if (typeof rank !== "number" || !Number.isInteger(rank) || seen.has(rank))
      return null;
    seen.add(rank);
    rows.push(item as RankedRow);
  }
  return [...rows].sort((left, right) => left.rank - right.rank);
}

/** The columns of a ranked list: the rank first, then the first entry's own fields in order. */
export function rankedColumns(rows: RankedRow[]): string[] {
  return ["rank", ...Object.keys(rows[0]).filter((name) => name !== "rank")];
}

/** One cell of a ranked list as text: a single value as it is, anything else as JSON. */
export function rankedCell(value: JsonValue | undefined): string {
  if (value === undefined) return "";
  return typeof value === "object" && value !== null
    ? JSON.stringify(value)
    : String(value);
}
