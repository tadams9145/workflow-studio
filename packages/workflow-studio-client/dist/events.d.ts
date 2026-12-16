import type { Run } from "./types.js";
declare const eventTypes: readonly ["submitted", "worker_started", "recovery_queued", "retry_scheduled", "review_waiting", "review_decided", "review_rejected", "completed", "blocked", "run_blocked", "reconciled"];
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
export type RunEventPageOptions = RunEventOptions & {
    maxPages?: number;
};
export declare function isEventPath(path: string): boolean;
export declare function runEventsPath(runId: string, cursor: string | undefined, limit: number): string;
export declare function checkEventPage(value: unknown, runId: string, limit: number, cursor?: string): RunEventPage;
export declare function iterateEventPages(read: (options: RunEventOptions) => Promise<RunEventPage>, { cursor, limit, signal, maxPages }?: RunEventPageOptions): AsyncGenerator<RunEventPage, void, void>;
export {};
