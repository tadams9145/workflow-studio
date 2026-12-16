import type { Client } from "./index.js";
import type { PricingInputs, PricingKeyStatus, PricingRequestStatus, PricingResult } from "./pricing-wire.js";
import type { ReleaseEligibility } from "./release-binding.js";
import type { ReleaseContract } from "./release-contract.js";
export type PricingRequestHandle = {
    /** After submit, this is the acknowledgement until status or result verifies it by key. */
    readonly reference: string;
    status(): Promise<PricingRequestStatus>;
    result(): Promise<PricingResult>;
};
/** Source-ID admission for a certified pricing release. A reference precedes a run. */
export declare class PricingWorkflow {
    #private;
    constructor(client: Client, source: string | ReleaseContract);
    validateInputs(inputs: unknown): PricingInputs;
    checkRelease(): Promise<ReleaseEligibility>;
    /** Keep the original key. The first status or result read checks the acknowledged
     * reference against that key before trusting a run or an approval. */
    submit<Input extends PricingInputs>(inputs: Input & Record<Exclude<keyof Input, keyof PricingInputs>, never>, options: {
        requestKey: string;
        recovery?: boolean;
    }): Promise<PricingRequestHandle>;
    /** Reopen a previously verified reference. For a bare acknowledgement or
     * a lost response, recover by the original request key instead. */
    reopen(reference: string, requestId: string): PricingRequestHandle;
    /** An unrecorded key can still be in flight. Only giveUpRequest can close it. */
    recover(requestKey: string, requestId: string): Promise<PricingRequestHandle | null>;
    giveUpRequest(requestKey: string): Promise<Exclude<PricingKeyStatus, {
        state: "unrecorded";
    }>>;
}
export declare function bindPricingWorkflow(client: Client, releaseContractJson: string | ReleaseContract): PricingWorkflow;
