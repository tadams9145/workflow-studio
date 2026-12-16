import type { Run } from "./types.js";
export declare function jsonData(value: unknown, depth?: number, maxDepth?: number): void;
export declare function reviewTime(value: string): bigint | undefined;
export declare function runStatus(status: unknown): status is Run["status"];
export declare function isWireTimestamp(value: unknown): value is string;
