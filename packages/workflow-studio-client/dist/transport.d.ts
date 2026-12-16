export type TransportOptions = {
    method: string;
    headers: Record<string, string>;
    body?: string;
    redirect: "error";
    signal?: AbortSignal;
};
export type TransportResponse = {
    status: number;
    json(): Promise<unknown>;
    /** Optional original JSON text for lossless Python-compatible digest checks. */
    text?(): Promise<string>;
};
export type Transport = (path: string, options: TransportOptions) => Promise<TransportResponse>;
export type LoopbackTransport = Transport & {
    close(): void;
};
export type LoopbackTransportOptions = {
    timeoutMs?: number;
    fetch?: typeof globalThis.fetch;
};
export type ApplicationTransportOptions = LoopbackTransportOptions & {
    token(): string | Promise<string>;
    allowInsecureLoopback?: boolean;
};
export declare function createLoopbackTransport(baseUrl: string, options?: LoopbackTransportOptions): LoopbackTransport;
export declare function createApplicationTransport(baseUrl: string, options: ApplicationTransportOptions): LoopbackTransport;
