import type { ReleaseContract, ReleaseManifest } from "./release-contract.js";
export type ReleaseCompatibilityStatus = "compatible" | "breaking" | "review_required";
export type ReleaseCompatibilityChange = {
    kind: Exclude<ReleaseCompatibilityStatus, "compatible">;
    code: string;
    path: string;
    remediation: string;
};
export type ReleaseCompatibilityReport = {
    schema_version: 1;
    status: ReleaseCompatibilityStatus;
    changes: ReleaseCompatibilityChange[];
};
export type ReleaseLockOptions = {
    generatorVersion?: string;
};
type ContractSource = ReleaseContract | string;
export declare function compareReleases(before: ContractSource, after: ContractSource): Promise<ReleaseCompatibilityReport>;
export declare function validateReleaseLock(lock: unknown, source: ContractSource, { generatorVersion }?: ReleaseLockOptions): Promise<ReleaseManifest>;
export {};
