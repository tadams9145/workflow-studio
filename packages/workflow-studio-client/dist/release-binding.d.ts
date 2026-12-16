import type { Client } from "./index.js";
import type { ReleaseContract, WorkflowShape } from "./release-contract.js";
type NoReplacement = {
    replacement_id: null;
    replacement_version: null;
};
type Replacement = {
    replacement_id: string;
    replacement_version: number;
};
declare const inactiveReasons: readonly ["published", "suspended", "declined", "retired"];
export type ReleaseEligibility = {
    workflow_id: string;
    release_id: string;
    release_digest: string;
} & (({
    eligible: true;
    reason: "active";
} & NoReplacement) | ({
    eligible: false;
    reason: "pricing_source_unavailable";
} & NoReplacement) | ({
    eligible: false;
    reason: (typeof inactiveReasons)[number];
} & (Replacement | NoReplacement)));
/** Both bindings verify the frozen material once. Eligibility is always a fresh read. */
export declare function releaseBinding(client: Client, source: string | ReleaseContract, verifyProtocol?: (contract: ReleaseContract) => Promise<void>): {
    release: import("./types.js").FrozenRelease;
    shape: WorkflowShape;
    verify: () => Promise<void>;
    verifyForWrite: (requestKey: string) => Promise<void>;
    checkRelease: () => Promise<ReleaseEligibility>;
};
export {};
