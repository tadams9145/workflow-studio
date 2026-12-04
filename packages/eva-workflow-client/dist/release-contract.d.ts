import type { CertifiedType } from "./certified-types.js";
import { Dependencies } from "./dependency-contract.js";
import type { FieldSpec, LogicFrozen, FrozenRelease, WorkflowExtension, WorkflowBundle, Step, Workflow } from "./types.js";
export type ReleaseContract = {
    schema_version: 1 | 2;
    release: FrozenRelease;
};
export type LogicManifestDigest = Pick<LogicFrozen, "id" | "version"> & Pick<LogicFrozen["definition"], "evaluator" | "language" | "profile">;
export type ExtensionManifestDigest = Pick<WorkflowExtension, "id" | "version" | "kind" | "effect">;
export type ReleaseManifest = {
    child_digests?: Record<string, string>;
    extension_digests?: Record<string, ExtensionManifestDigest>;
    schema_version: 1 | 2;
    logic_digests?: Record<string, LogicManifestDigest>;
    workflow_id: string;
    release_id: string;
    release_digest: string;
    release_version: number;
    operation_digests: Record<string, string>;
    generator_version: string;
};
export { matches, invalidRelease, checkPayload, PayloadError, } from "./schema-wire.js";
export { releaseIdPattern } from "./dependency-contract.js";
export declare const maxExtendedReleaseBytes: number;
export declare function parseReleaseJson(source: string, maxBytes?: number, maxDepth?: number): unknown;
export declare function parseReleaseDocument(source: string): unknown;
type GraphShape = {
    publishes: Map<string, FieldSpec[]>;
    publishesDraft: boolean;
    review?: Step;
};
export type WorkflowShape = GraphShape & {
    dependencies: Dependencies;
    /** The definition this release carries, as the types known for checking its runs. */
    types: readonly CertifiedType[];
};
/**
 * Read a certified type from its stored form and compute the pin a workflow of that type
 * carries. What is read, checked and kept is a private copy taken before the first wait
 * and frozen all the way down, so nothing its owner does to the object given, then or
 * later, changes what the type accepts.
 */
export declare function certifiedType(value: unknown): Promise<CertifiedType>;
/** Resolve output fields from an already authenticated or verified child release. */
export declare function childOutputFields(value: FrozenRelease): FieldSpec[];
export declare function prepareReleaseContract(value: unknown): {
    contract: ReleaseContract;
    shape: WorkflowShape;
};
export declare function verifyReleaseContract(contract: ReleaseContract, shape: WorkflowShape): Promise<ReleaseContract>;
export declare function checkReleaseContract(value: unknown, releaseId?: string): Promise<ReleaseContract>;
export declare function getVerifiedShape(contract: ReleaseContract): WorkflowShape;
export declare function parseReleaseContract(source: string): Promise<ReleaseContract>;
export declare function validateWorkflowPins(spec: Workflow): Promise<void>;
export declare function validateExtendedBundle(value: unknown, workflowId?: string): Promise<WorkflowBundle>;
/** Whether a bundle names or carries a certified type, however the entry is written. */
export declare function namesCertifiedType(bundle: unknown): boolean;
/**
 * Check a bundle of either version in full. A version-1 bundle with no type is otherwise
 * left to the Studio; one that names or carries a type is held to the type here as well.
 */
export declare function validateCertifiedBundle(value: unknown, workflowId?: string): Promise<WorkflowBundle>;
/**
 * Whether a version-1 bundle that names no type fits the built-in type that reserves its
 * workflow ID. Such a workflow belongs to its type by its ID alone, so the bundle has no
 * entry that says so. It is read as the SDK stores it, so one that leaves its defaults
 * out is held to the type all the same. A bundle of any other workflow is not looked at.
 */
export declare function fitsReservedType(bundle: unknown): boolean;
export declare function parseWorkflowBundle(source: string): Promise<WorkflowBundle>;
