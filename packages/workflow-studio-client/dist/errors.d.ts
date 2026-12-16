export type RequestOutcome = "unknown" | "rejected" | "read_only" | "not_sent";
export declare class StudioRequestError extends Error {
    statusCode?: number | undefined;
    requestKey?: string | undefined;
    code: string;
    outcome: RequestOutcome;
    field?: string | undefined;
    nodeId?: string | undefined;
    constructor(message: string, statusCode?: number | undefined, requestKey?: string | undefined, code?: string, outcome?: RequestOutcome, field?: string | undefined, nodeId?: string | undefined);
    /** Set when a standby refused the request and named how long to wait before repeating. */
    retryAfterSeconds?: number;
    /** Informational only. A caller must separately choose and verify a new release. */
    replacementId?: string;
    replacementVersion?: number;
}
export declare class StudioObservationAborted extends Error {
    runId: string;
    constructor(runId: string);
}
export declare function markRecovery(error: StudioRequestError, recovery?: boolean): void;
export declare const refusalStatusCodes: Readonly<Record<number, readonly string[]>>;
export declare function invalidRequest(message: string, field?: string): StudioRequestError;
export declare function responseError(status: number, detail: unknown, readOnly: boolean, knownFields: ReadonlySet<string>, knownNodes: ReadonlySet<string>, callerPath?: string): StudioRequestError;
