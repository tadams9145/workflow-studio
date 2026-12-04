import type { CertifiedType, Reviewed } from "./certified-types.js";
import type { ChildPin, FieldSpec, FrozenRelease, JsonValue, LogicFrozen, Workflow, WorkflowExtension } from "./types.js";
export declare const releaseIdPattern: RegExp;
/** Both protected Finance workflows: the original and the demo's pricing review. */
export declare function isFinanceWorkflow(id: unknown): boolean;
/**
 * What an approval lets a workflow save. A certified workflow saves what the reviewer
 * saw less its one labelled AI draft; whether a draft may be present comes from the
 * pinned graph and the governing type, never from the packet. A workflow that no type
 * governs keeps the exact-packet rule. `types` are the definitions known here besides
 * the built-in ones, such as the one a release carries. Returns undefined when the
 * packet does not fit the pinned review, or the workflow names a type not known here.
 */
export declare function approvedResult(spec: Workflow, fields: Record<string, JsonValue>, origins: Record<string, string>, types?: Iterable<CertifiedType>): Reviewed | undefined;
/** Check the optional model evidence on a receipt: who answered, and with what status. */
export declare function modelReceipt(value: unknown, origin: unknown, payload: Record<string, unknown>): void;
export declare function childPin(value: unknown): ChildPin;
export declare function prepareExtension(value: unknown): WorkflowExtension;
export declare class Dependencies {
    private team?;
    readonly logic: Map<string, LogicFrozen>;
    readonly children: Map<string, FrozenRelease>;
    readonly extensions: Map<string, WorkflowExtension>;
    private readonly logicIds;
    private readonly extensionIds;
    private readonly checks;
    private nodes;
    constructor(team?: string | undefined);
    enter(nodes: number, depth: number): void;
    addLogic(frozen: LogicFrozen): void;
    addExtension(digest: string, extension: WorkflowExtension): void;
    addChild(child: FrozenRelease, ancestry: ReadonlySet<string>): void;
    /** Hold content to the digest its pin claims, checked with the other digests. */
    expect(digest: string, material: unknown): void;
    /** Take over the digest checks of content that was bounded on its own. */
    adopt(other: Dependencies): void;
    verifyDigests(): Promise<void>;
    private record;
}
export declare function dependencyManifest(dependencies: Dependencies): {
    logic_digests: {
        [k: string]: {
            id: string;
            version: number;
            evaluator: string;
            language: "eva.logic/1";
            profile: "bounded/1";
        };
    };
    child_digests?: {
        [k: string]: string;
    } | undefined;
    extension_digests?: {
        [k: string]: {
            id: string;
            version: number;
            kind: "synthetic_service" | "wasm_i32";
            effect: "pure" | "write";
        };
    } | undefined;
};
export declare function projectedFields(fields: ReadonlyMap<string, FieldSpec[]>): FieldSpec[];
