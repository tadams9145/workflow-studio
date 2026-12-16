import { wireFloat } from "./canonical.js";
import { invalidRequest, StudioRequestError } from "./errors.js";
import { matches, releaseIdPattern } from "./release-contract.js";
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
];
const runIdPattern = /^run_[a-f0-9]{24}$/;
const eventIdPattern = /^evt_[a-f0-9]{24}$/;
const cursorPattern = /^[A-Za-z0-9_-]{1,128}$/;
const digestPattern = /^[a-f0-9]{64}$/;
const eventPath = /^\/api\/(?:runs\/run_[a-f0-9]{24}|finance\/cases\/ACR-[0-9]{1,24})\/events\?limit=(?:[1-9][0-9]?|100)(?:&cursor=[A-Za-z0-9_-]{1,128})?$/;
export function isEventPath(path) {
    return matches(path, eventPath);
}
export function runEventsPath(runId, cursor, limit) {
    if (!matches(runId, runIdPattern))
        throw invalidRequest("Invalid Studio run identifier.");
    if (!Number.isInteger(limit) || limit < 1 || limit > 100)
        throw invalidRequest("Use an event page size from 1 to 100.", "limit");
    if (cursor !== undefined && !matches(cursor, cursorPattern))
        throw invalidRequest("Invalid Studio event cursor.", "cursor");
    return `/runs/${runId}/events?limit=${limit}${cursor === undefined ? "" : "&cursor=" + cursor}`;
}
function invalidEvents() {
    return new StudioRequestError("Invalid Studio run event page.", undefined, undefined, "invalid_response", "read_only");
}
function record(value, keys) {
    if (!value ||
        typeof value !== "object" ||
        Array.isArray(value) ||
        Object.keys(value).length !== keys.length ||
        !keys.every((key) => Object.hasOwn(value, key)))
        throw invalidEvents();
    return value;
}
export function checkEventPage(value, runId, limit, cursor) {
    const page = record(value, [
        "schema_version",
        "run_id",
        "release_id",
        "release_digest",
        "events",
        "next_cursor",
        "has_more",
    ]);
    if (page.schema_version !== 1 ||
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
        (!page.events.length && cursor !== undefined && page.next_cursor !== cursor))
        throw invalidEvents();
    const ids = new Set();
    let previous;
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
        if (!matches(event.event_id, eventIdPattern) ||
            ids.has(event.event_id) ||
            event.run_id !== page.run_id ||
            event.release_id !== page.release_id ||
            event.release_digest !== page.release_digest ||
            typeof event.sequence !== "number" ||
            !Number.isSafeInteger(event.sequence) ||
            event.sequence < 1 ||
            wireFloat(event, "sequence") ||
            !isWireTimestamp(event.time) ||
            !eventTypes.includes(event.type) ||
            !runStatus(event.status) ||
            ((event.type === "run_blocked") !== (event.code === "access_revoked")) ||
            (event.code != null && event.code !== "access_revoked") ||
            (event.type === "run_blocked" && event.status !== "blocked") ||
            (previous && event.sequence !== previous.sequence + 1))
            throw invalidEvents();
        ids.add(event.event_id);
        previous = event;
    }
    return page;
}
export async function* iterateEventPages(read, { cursor, limit = 100, signal, maxPages = 10 } = {}) {
    if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > 100)
        throw invalidRequest("Use an event page count from 1 to 100.", "maxPages");
    const cursors = new Set(cursor === undefined ? [] : [cursor]);
    const ids = new Set();
    let sequence;
    let releaseId;
    let digest;
    for (let index = 0; index < maxPages; index++) {
        const page = await read({ cursor, limit, signal });
        if (releaseId !== undefined &&
            (page.release_id !== releaseId || page.release_digest !== digest))
            throw invalidEvents();
        releaseId = page.release_id;
        digest = page.release_digest;
        const first = page.events[0];
        if (!first && sequence !== undefined)
            throw invalidEvents();
        if (first) {
            if (cursors.has(page.next_cursor) ||
                (sequence !== undefined && first.sequence !== sequence + 1))
                throw invalidEvents();
            for (const event of page.events) {
                if (ids.has(event.event_id))
                    throw invalidEvents();
                ids.add(event.event_id);
            }
            sequence = page.events.at(-1).sequence;
        }
        cursor = page.next_cursor;
        cursors.add(cursor);
        const more = page.has_more;
        yield page;
        if (!more)
            return;
    }
}
