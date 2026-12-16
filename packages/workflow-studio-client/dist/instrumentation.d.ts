import type { Run } from "./types.js";
declare const operations: readonly ["submit_run", "get_run", "get_run_events", "get_evidence"];
export type StudioOperation = (typeof operations)[number];
export type StudioInstrumentationEvent = {
    operation: StudioOperation;
    status: "ok" | "error" | Run["status"];
    durationMs: number;
    runId?: string;
    releaseId?: string;
    stepId?: string;
};
export type StudioInstrumentation = (event: Readonly<StudioInstrumentationEvent>) => void | Promise<void>;
export type ClientOptions = {
    instrumentation?: StudioInstrumentation;
};
export type StudioTracer = {
    startSpan(name: string, options: {
        attributes: Record<string, string | number>;
        startTime: number;
    }): {
        end(time?: number): void;
    };
};
type Metadata = Pick<StudioInstrumentationEvent, "runId" | "releaseId" | "stepId">;
type Summary = Metadata & {
    status?: Run["status"];
};
export declare function instrument<T>(hook: StudioInstrumentation | undefined, operation: StudioOperation, metadata: Metadata, action: () => Promise<T>, summarize: (result: T) => Summary): Promise<T>;
/** Adapt a caller-owned tracer without loading OpenTelemetry or configuring export. */
export declare function createOpenTelemetryInstrumentation(tracer: StudioTracer): StudioInstrumentation;
export {};
