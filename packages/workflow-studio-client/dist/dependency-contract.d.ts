import type { CertifiedType, Reviewed } from "./certified-types.js";
import type { JsonValue, LogicFrozen, Workflow } from "./types.js";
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
export declare class Dependencies {
    readonly logic: Map<string, LogicFrozen>;
    private readonly logicIds;
    private readonly checks;
    private nodes;
    enter(nodes: number): void;
    addLogic(frozen: LogicFrozen): void;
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
            language: "workflow-studio.logic/1";
            profile: "bounded/1";
        };
    };
};
