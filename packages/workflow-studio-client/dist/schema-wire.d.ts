import { StudioRequestError } from "./errors.js";
import type { FieldSpec, ValueSchema } from "./types.js";
export declare const namePattern: RegExp;
export declare const outputPattern: RegExp;
export type Data = Record<string, unknown>;
export declare function matches(value: unknown, pattern: RegExp): value is string;
export declare function invalidRelease(message?: string): StudioRequestError;
export declare function requireValid(condition: unknown): asserts condition;
export declare function object(value: unknown, keys?: string, optional?: string): Data;
export declare function array(value: unknown, max: number, min?: number): unknown[];
export declare function integer(data: object, key: string, value: unknown, min: number, max: number): boolean;
export declare function boundedText(value: unknown, max: number, min?: number): boolean;
export declare function scalar(value: unknown): boolean;
export declare function validDate(value: string): boolean;
export declare class PayloadError extends Error {
    readonly field?: string | undefined;
    constructor(field?: string | undefined);
}
export declare function checkValue(schema: ValueSchema, value: unknown, floating: boolean, field?: string): void;
export declare function checkPayload(fields: readonly FieldSpec[], value: unknown, parent?: string): void;
export declare function fieldList(value: unknown, depth?: number, min?: number): number;
export declare function logicFieldList(value: unknown): FieldSpec[];
export declare function safeLogicField(value: unknown): value is string;
