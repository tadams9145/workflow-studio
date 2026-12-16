import type { CertifiedTypeDefinition, JsonValue, Operation, Step, TypePin, TypeRole, Workflow } from "./types.js";
/** A validated definition and the pin a workflow of that type carries. */
export type CertifiedType = {
    readonly pin: TypePin;
    readonly definition: CertifiedTypeDefinition;
};
/** A way a workflow departs from its type. The Studio words these; the client counts them. */
export type TypeIssue = {
    code: string;
    node_id: string | null;
    field: string | null;
};
export type Reviewed = {
    fields: Record<string, JsonValue>;
    origins: Record<string, string>;
};
/** The review packet field that carries the one labelled AI draft. No block maps into it. */
export declare const aiDraftField = "ai_summary";
/** A workflow names a certified type that is unknown, ambiguous or not the pinned one. */
export declare class TypeUnavailable extends Error {
}
/** Freeze plain JSON all the way down, through containers that are already frozen. */
export declare function deepFreeze<Value>(value: Value): Value;
/**
 * Every certified type that reserves a workflow ID, as shipped with this package. A
 * workflow with a reserved ID is governed by its type wherever it is checked.
 */
export declare function builtinTypes(): readonly CertifiedType[];
/**
 * Return the certified type a workflow belongs to, or undefined for an uncertified one.
 * A pin that names an unknown type, a different version of a known one, or a type other
 * than the one that reserves this workflow's ID is refused, never ignored. So are two
 * types that reserve the same workflow ID.
 */
export declare function applicable(spec: Workflow, known: Iterable<CertifiedType>): CertifiedType | undefined;
/**
 * Return the definition carried with a workflow as the types known for checking it. A
 * pinned workflow travels with exactly the definition its pin names, and a workflow with
 * no pin with none. A workflow governed through a reserved ID alone carries nothing.
 */
export declare function carriedTypes(spec: Workflow, kind: CertifiedType | undefined): CertifiedType[];
/** The type that governs a workflow among the definitions given and the built-in ones. */
export declare function governingType(spec: Workflow, types?: Iterable<CertifiedType>): CertifiedType | undefined;
/**
 * Compare two JSON values as the SDK compares them for a certified type, and as the
 * engine compares a condition: 1 and 1.0 are one number, a boolean equals only the same
 * boolean, and every other value equals only itself.
 */
export declare function sameValue(left: unknown, right: unknown): boolean;
/** Name the one text field an AI draft operation returns, or nothing if it has none. */
export declare function draftOutput(operation: Operation): string | undefined;
/** Whether an operation on this connection writes an AI draft. */
export declare function writesDraft(connection: unknown): boolean;
/**
 * Hold the operations a workflow would run to the type's AI policy: the block marked as
 * the AI draft, and no other, runs an operation that writes a draft of one text field.
 */
export declare function checkParts(kind: CertifiedType, catalog: ReadonlyMap<string, Operation>): TypeIssue[];
export declare function roleKey(role: TypeRole): string;
export declare function nodeKey(node: Step): string;
/**
 * Return every way a workflow departs from its certified type. An empty result means
 * the graph fits the type; the operations behind its blocks are held to it separately.
 */
export declare function structure(spec: Workflow, kind: CertifiedType): TypeIssue[];
/**
 * Everything a governing type holds against a workflow and the operations it runs.
 * `types` are the definitions known here besides the built-in ones. A workflow that no
 * type governs has no issues of this kind.
 */
export declare function certifiedIssues(spec: Workflow, catalog: ReadonlyMap<string, Operation>, types?: Iterable<CertifiedType>): TypeIssue[];
/** Name the block whose AI draft the reviewer may see, from the pinned graph alone. */
export declare function annotationSource(spec: Workflow, kind: CertifiedType): string | undefined;
/**
 * Return what an approval of this packet lets a certified workflow save, or undefined
 * when the packet does not fit the pinned review. The save carries what the reviewer saw
 * less the one labelled AI draft. Whether a draft may be present comes from the pinned
 * graph, never from the packet. Every field that is kept carries an origin the shared
 * policy admits as not written by AI.
 */
export declare function savedFields(spec: Workflow, kind: CertifiedType, fields: Record<string, JsonValue>, origins: Record<string, string>): Reviewed | undefined;
