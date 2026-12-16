import type { FrozenRelease } from "./types.js";
export type PricingInputs = {
    request_id: string;
};
export type PricingFinding = {
    rule_version: string;
    label: "source" | "AI-assisted";
};
export type PricingResult = PricingInputs & {
    resubmission: number;
    route: "standard-review" | "senior-review" | "return-to-preparer";
    approval_level: "standard" | "senior";
    findings: PricingFinding[];
    packet_digest: string;
};
declare const otherStates: readonly ["queued", "held", "in_review", "returned", "closed", "expired"];
export type PricingRunStatus = (typeof otherStates)[number] | "approved";
type Identity = PricingInputs & {
    reference: string;
    workflow_id: string;
    release_id: string;
    release_digest: string;
};
type Admitted = Identity & {
    state: "admitted";
    existing: boolean;
    run_id: string;
    resubmission: number;
};
type Approved = Admitted & {
    run_status: "approved";
    packet_digest: string;
};
export type PricingRequestStatus = (Identity & {
    state: "being_admitted";
}) | (Identity & {
    state: "refused";
    code: "request_not_available" | "source_wait_expired";
}) | (Admitted & {
    run_status: (typeof otherStates)[number];
}) | Approved;
export type PricingKeyStatus = {
    state: "unrecorded";
} | {
    state: "abandoned";
} | PricingRequestStatus;
export declare const sourceRequestId: RegExp;
export declare function admissionReference(value: unknown): string;
export declare function pricingStatus(value: unknown, release: Pick<FrozenRelease, "id" | "workflow_id" | "digest">, requestId?: string, reference?: string): PricingRequestStatus;
export declare function pricingKeyStatus(value: unknown, release: Pick<FrozenRelease, "id" | "workflow_id" | "digest">, requestId?: string): PricingKeyStatus;
/** A request must advance from its starting observation. Overlapping reads can
 * finish out of order, so compare those two observations in the possible order. */
export declare function observedStatus(before: PricingRequestStatus | undefined, latest: PricingRequestStatus | undefined, incoming: PricingRequestStatus): PricingRequestStatus;
export declare function pricingResult(value: unknown, approved: Approved): PricingResult;
export {};
