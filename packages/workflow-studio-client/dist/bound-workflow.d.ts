import type { Client } from "./index.js";
import type { RunEventOptions, RunEventPage, RunEventPageOptions } from "./events.js";
import type { ReleaseContract } from "./release-contract.js";
import type { ReleaseEligibility } from "./release-binding.js";
import type { EvidenceTrace, JsonValue, Run, TraceEvidenceOptions, WatchRunOptions } from "./types.js";
type Fields = Record<string, JsonValue>;
export type WorkflowTraceOptions = TraceEvidenceOptions & {
    receiptId?: string;
};
type CompletedRun = Run & {
    status: "completed";
    result: NonNullable<Run["result"]>;
};
export type WorkflowOutcome<Outputs> = {
    state: "completed";
    run: CompletedRun;
    fields: Outputs;
    approved: boolean;
} | {
    state: "awaiting_review";
    run: Run & {
        status: "awaiting_review";
    };
    approved: false;
} | {
    state: "blocked";
    run: Run & {
        status: "blocked";
    };
    approved: false;
} | {
    state: "rejected";
    run: Run & {
        status: "rejected";
    };
    approved: false;
};
export type WorkflowRunHandle<Outputs> = {
    readonly id: string;
    inspect(signal?: AbortSignal): Promise<Run>;
    observe(options?: WatchRunOptions): Promise<WorkflowOutcome<Outputs>>;
    getEvents(options?: RunEventOptions): Promise<RunEventPage>;
    eventPages(options?: RunEventPageOptions): AsyncGenerator<RunEventPage, void, void>;
    trace(options?: WorkflowTraceOptions): Promise<EvidenceTrace>;
};
import type { RequestStatus } from "./types.js";
export type BoundWorkflow<Inputs, Outputs> = {
    validateInputs(inputs: unknown): Inputs;
    checkRelease(): Promise<ReleaseEligibility>;
    submit(inputs: Inputs, options: {
        requestKey: string;
        recovery?: boolean;
    }): Promise<WorkflowRunHandle<Outputs>>;
    getRequestStatus(requestKey: string): Promise<RequestStatus>;
    giveUpRequest(requestKey: string): Promise<RequestStatus>;
    reopen(runId: string): WorkflowRunHandle<Outputs>;
};
export declare function bindWorkflow<Inputs extends object = Fields, Outputs extends object = Fields>(client: Client, source: string | ReleaseContract): BoundWorkflow<Inputs, Outputs>;
export {};
