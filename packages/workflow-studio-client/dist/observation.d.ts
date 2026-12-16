import type { Run, WatchRunOptions } from "./types.js";
export declare class StudioWaitTimeout extends Error {
    runId: string;
    constructor(runId: string);
}
export declare function observe<T>(runId: string, signal: AbortSignal | undefined, action: () => Promise<T>, interruption?: () => Error): Promise<T>;
export declare function pause(runId: string, milliseconds: number, signal: AbortSignal | undefined, interruption: () => Error): Promise<void>;
export declare function settled(run: Run): boolean;
export declare function watchSnapshots(runId: string, inspect: (signal: AbortSignal) => Promise<Run>, { timeoutMs, intervalMs, maxPolls, signal, }?: WatchRunOptions): AsyncGenerator<Run, void, void>;
