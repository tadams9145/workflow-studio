export declare function parseWireJson(source: string): unknown;
export declare function wireFloat(value: object, key: string): boolean;
/** Record that a number is written with a fraction, as 50.0 is, and digested that way. */
export declare function markWireFloat(value: object, key: string): void;
/** A copy of some entries of an object in which each number keeps its written form. */
export declare function wireEntries<Value>(source: Record<string, Value>, keys: readonly string[]): Record<string, Value>;
export declare function canonicalJson(value: unknown, preserveFloats?: boolean): string;
export declare function compactWireJson(value: unknown): string;
/** A copy of plain JSON that shares nothing with it and keeps each number's written form. */
export declare function wireCopy<Value>(value: Value): Value;
export declare function sha256(value: unknown): Promise<string>;
