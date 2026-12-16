import type { JsonRecord } from "./finance-models.js";
import type { Client } from "./index.js";
export declare class FinanceClient {
    private readonly client;
    constructor(client: Client);
    private request;
    policy(): Promise<JsonRecord>;
    cases(): Promise<JsonRecord>;
    case(acrId: string): Promise<JsonRecord>;
    updateCase(acrId: string, dossier: JsonRecord, options: {
        expectedGeneration: number;
        requestKey: string;
        reason?: string;
        recovery?: boolean;
    }): Promise<JsonRecord>;
    private verifyClaim;
    consume(runId: string, options: {
        requestKey: string;
        recovery?: boolean;
    }): Promise<JsonRecord>;
    appendEvent(acrId: string, event: JsonRecord, options: {
        requestKey: string;
        recovery?: boolean;
    }): Promise<JsonRecord>;
    events(acrId: string, options?: {
        cursor?: string;
        limit?: number;
    }): Promise<JsonRecord>;
    assign(acrId: string, assignee: string, options: {
        expectedGeneration: number;
        requestKey: string;
        recovery?: boolean;
    }): Promise<JsonRecord>;
}
