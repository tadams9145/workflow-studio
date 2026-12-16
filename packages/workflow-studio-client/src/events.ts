import { wireFloat } from "./canonical.js";
import { invalidRequest, StudioRequestError } from "./errors.js";
import { matches, releaseIdPattern } from "./release-contract.js";
import type { Run } from "./types.js";
import { isWireTimestamp, runStatus } from "./wire.js";

const eventTypes = [
  "submitted",
  "worker_started",
  "recovery_queued",
  "retry_scheduled",
  "review_waiting",
  "review_decided",
  "review_rejected",
  "completed",
  "blocked",
  "run_blocked",
  "reconciled",
] as const;

export type RunEvent = {
  event_id: string;
  run_id: string;
  release_id: string;
  release_digest: string;
  sequence: number;
  time: string;
  type: (typeof eventTypes)[number];
  status: Run["status"];
  code?: "access_revoked" | null;
};
export type RunEventPage = {
  schema_version: 1;
  run_id: string;
  release_id: string;
  release_digest: string;
  events: RunEvent[];
  next_cursor: string;
  has_more: boolean;
};
export type RunEventOptions = {
  cursor?: string;
  limit?: number;
  signal?: AbortSignal;
};
export type RunEventPageOptions = RunEventOptions & { maxPages?: number };

const runIdPattern = /^run_[a-f0-9]{24}$/;
const eventIdPattern = /^evt_[a-f0-9]{24}$/;
const cursorPattern = /^[A-Za-z0-9_-]{1,128}$/;
const digestPattern = /^[a-f0-9]{64}$/;
const eventPath =
  /^\/api\/(?:runs\/run_[a-f0-9]{24}|finance\/cases\/ACR-[0-9]{1,24})\/events\?limit=(?:[1-9][0-9]?|100)(?:&cursor=[A-Za-z0-9_-]{1,128})?$/;
type Data = Record<string, unknown>;

export function isEventPath(path: string): boolean {
  return matches(path, eventPath);
}

export function runEventsPath(
  runId: string,
  cursor: string | undefined,
  limit: number,
): string {
  if (!matches(runId, runIdPattern))
    throw invalidRequest("Invalid Studio run identifier.");
  if (!Number.isInteger(limit) || limit < 1 || limit > 100)
    throw invalidRequest("Use an event page size from 1 to 100.", "limit");
  if (cursor !== undefined && !matches(cursor, cursorPattern))
    throw invalidRequest("Invalid Studio event cursor.", "cursor");
  return `/runs/${runId}/events?limit=${limit}${cursor === undefined ? "" : "&cursor=" + cursor}`;
}

function invalidEvents(): StudioRequestError {
  return new StudioRequestError(
    "Invalid Studio run event page.",
    undefined,
    undefined,
    "invalid_response",
    "read_only",
  );
}

function record(value: unknown, keys: string[]): Data {
  if (
    !value ||
    typeof value !== "object" ||
    Array.isArray(value) ||
    Object.keys(value).length !== keys.length ||
    !keys.every((key) => Object.hasOwn(value, key))
  )
    throw invalidEvents();
  return value as Data;
}

export function checkEventPage(
  value: unknown,
  runId: string,
  limit: number,
  cursor?: string,
): RunEventPage {
  const page = record(value, [
    "schema_version",
    "run_id",
    "release_id",
    "release_digest",
    "events",
    "next_cursor",
    "has_more",
  ]);
  if (
    page.schema_version !== 1 ||
    wireFloat(page, "schema_version") ||
    page.run_id !== runId ||
    !matches(page.release_id, releaseIdPattern) ||
    !matches(page.release_digest, digestPattern) ||
    !Array.isArray(page.events) ||
    page.events.length > limit ||
    !matches(page.next_cursor, cursorPattern) ||
    typeof page.has_more !== "boolean" ||
    (page.has_more && !page.events.length) ||
    (page.events.length && page.next_cursor === cursor) ||
    (!page.events.length && cursor !== undefined && page.next_cursor !== cursor)
  )
    throw invalidEvents();
  const ids = new Set<string>();
  let previous: RunEvent | undefined;
  for (const value of page.events) {
    const event = record(value, [
      "event_id",
      "run_id",
      "release_id",
      "release_digest",
      "sequence",
      "time",
      "type",
      "status",
      ...(value !== null && typeof value === "object" && Object.hasOwn(value, "code") ? ["code"] : []),
    ]);
    if (
      !matches(event.event_id, eventIdPattern) ||
      ids.has(event.event_id) ||
      event.run_id !== page.run_id ||
      event.release_id !== page.release_id ||
      event.release_digest !== page.release_digest ||
      typeof event.sequence !== "number" ||
      !Number.isSafeInteger(event.sequence) ||
      event.sequence < 1 ||
      wireFloat(event, "sequence") ||
      !isWireTimestamp(event.time) ||
      !(eventTypes as readonly unknown[]).includes(event.type) ||
      !runStatus(event.status) ||
      ((event.type === "run_blocked") !== (event.code === "access_revoked")) ||
      (event.code != null && event.code !== "access_revoked") ||
      (event.type === "run_blocked" && event.status !== "blocked") ||
      (previous && event.sequence !== previous.sequence + 1)
    )
      throw invalidEvents();
    ids.add(event.event_id);
    previous = event as RunEvent;
  }
  return page as RunEventPage;
}

export async function* iterateEventPages(
  read: (options: RunEventOptions) => Promise<RunEventPage>,
  { cursor, limit = 100, signal, maxPages = 10 }: RunEventPageOptions = {},
): AsyncGenerator<RunEventPage, void, void> {
  if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > 100)
    throw invalidRequest("Use an event page count from 1 to 100.", "maxPages");
  const cursors = new Set(cursor === undefined ? [] : [cursor]);
  const ids = new Set<string>();
  let sequence: number | undefined;
  let releaseId: string | undefined;
  let digest: string | undefined;
  for (let index = 0; index < maxPages; index++) {
    const page = await read({ cursor, limit, signal });
    if (
      releaseId !== undefined &&
      (page.release_id !== releaseId || page.release_digest !== digest)
    )
      throw invalidEvents();
    releaseId = page.release_id;
    digest = page.release_digest;
    const first = page.events[0];
    if (!first && sequence !== undefined) throw invalidEvents();
    if (first) {
      if (
        cursors.has(page.next_cursor) ||
        (sequence !== undefined && first.sequence !== sequence + 1)
      )
        throw invalidEvents();
      for (const event of page.events) {
        if (ids.has(event.event_id)) throw invalidEvents();
        ids.add(event.event_id);
      }
      sequence = page.events.at(-1)!.sequence;
    }
    cursor = page.next_cursor;
    cursors.add(cursor);
    const more = page.has_more;
    yield page;
    if (!more) return;
  }
}
