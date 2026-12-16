import { callerRequest, pricingKey, pricingKeyPath, pricingReference, pricingRequests, } from "./application-paths.js";
import { sha256 } from "./canonical.js";
import { invalidRequest, markRecovery, StudioRequestError } from "./errors.js";
import { admissionReference, observedStatus, pricingKeyStatus, pricingResult, pricingStatus, sourceRequestId, } from "./pricing-wire.js";
import { releaseBinding } from "./release-binding.js";
import { invalidRelease, matches, object } from "./schema-wire.js";
import { jsonData } from "./wire.js";
// The reviewed descriptors in packs/pricing_review_v{2,3}.py. A self-consistent
// release with a different descriptor has no supported caller projection here.
const typeDigests = {
    2: "d0da76ee6b9b9cf08e1457ceaeb9f22d62a14731ad6df15c2c49983a930649d5",
    3: "abd22310dc28595adc2438511a4a5f20bbc2d50dd875c0bad83ce7b235df0433",
};
// As in workflow_studio_sdk.capabilities, a release can omit optional operations,
// but the dedicated executor only implements these reviewed definitions.
const operationDigests = new Map([
    ["pricing-v2.read-request.v1", "0f17d5ee8094d563063580fc16502e8ac694d93ccf18004818549f443e2943f7"],
    ["pricing-v2.read-context.v1", "a072a74a514900a8053ebbd0132a6fe90a40fc84ac2feef23e62f434a8f47abf"],
    ["extract-from-attachments", "a4df290d81442469467c86ba35e13f1e2f7c7da865ce482dc46457c0fac60097"],
    ["pricing-summary-v2", "39711719d7a11083895589722f095b980804540725642b908248dd6bee184749"],
]);
async function verifyOperations(contract) {
    for (const [id, operation] of Object.entries(contract.release.material.operations)) {
        if (operationDigests.get(id) !== (await sha256(operation)))
            throw invalidRelease("Unsupported pricing operation in the pinned Studio release.");
    }
}
function checkKey(key) {
    if (!pricingKey(key))
        throw invalidRequest("Invalid pricing request key.");
}
function checkRequestId(requestId) {
    if (!matches(requestId, sourceRequestId))
        throw invalidRequest("Invalid pricing source request ID.", "request_id");
}
function writeError(error, requestKey, recovery) {
    const safe = error instanceof StudioRequestError
        ? error
        : new StudioRequestError("Invalid Studio pricing response.");
    safe.requestKey = requestKey;
    // Response validation after dispatch cannot establish that no admission occurred.
    if (safe.outcome === "read_only")
        safe.outcome = "unknown";
    markRecovery(safe, recovery);
    throw safe;
}
/** Source-ID admission for a certified pricing release. A reference precedes a run. */
export class PricingWorkflow {
    #client;
    #binding;
    constructor(client, source) {
        this.#client = client;
        this.#binding = releaseBinding(client, source, verifyOperations);
        const pin = this.#binding.release.material.spec.certified_type;
        if (pin?.id !== "pricing-review" ||
            (pin.version !== 2 && pin.version !== 3) ||
            pin.digest !== typeDigests[pin.version])
            throw invalidRelease("Use a supported, certified pricing review release.");
    }
    validateInputs(inputs) {
        try {
            jsonData(inputs, 0, 64);
            const { request_id } = object(inputs, "request_id");
            if (matches(request_id, sourceRequestId))
                return { request_id };
        }
        catch {
            // Never include rejected input or an accessor's error in the diagnostic.
        }
        throw new StudioRequestError("Provide one pricing source request ID.", undefined, undefined, "invalid_inputs", "not_sent", "request_id");
    }
    checkRelease() {
        return this.#binding.checkRelease();
    }
    /** Keep the original key. The first status or result read checks the acknowledged
     * reference against that key before trusting a run or an approval. */
    async submit(inputs, options) {
        const { requestKey, recovery = false } = options ?? {};
        checkKey(requestKey);
        if (typeof recovery !== "boolean")
            throw invalidRequest("Invalid pricing recovery option.");
        try {
            const { request_id } = this.validateInputs(inputs);
            await this.#binding.verifyForWrite(requestKey);
            const { workflow_id, id: release_id } = this.#binding.release;
            const response = await this.#client[callerRequest](pricingRequests, "POST", {
                workflow_id,
                request_id,
                key: requestKey,
                release_id,
            });
            return this.#handle(admissionReference(response), request_id, { requestKey });
        }
        catch (error) {
            writeError(error, requestKey, recovery);
        }
    }
    /** Reopen a previously verified reference. For a bare acknowledgement or
     * a lost response, recover by the original request key instead. */
    reopen(reference, requestId) {
        if (!matches(reference, pricingReference))
            throw invalidRequest("Invalid pricing admission reference.");
        checkRequestId(requestId);
        return this.#handle(reference, requestId);
    }
    /** An unrecorded key can still be in flight. Only giveUpRequest can close it. */
    async recover(requestKey, requestId) {
        checkKey(requestKey);
        checkRequestId(requestId);
        await this.#binding.verify();
        const previous = await this.#byKey(requestKey, requestId);
        return previous && this.#handle(previous.reference, requestId, { previous });
    }
    async #byKey(requestKey, requestId) {
        try {
            const response = await this.#client[callerRequest](pricingKeyPath(requestKey));
            const current = pricingKeyStatus(response, this.#binding.release, requestId);
            if (current.state === "unrecorded")
                return null;
            if (current.state === "abandoned")
                throw new StudioRequestError("This pricing request key was abandoned.", undefined, requestKey, "request_abandoned", "read_only");
            return current;
        }
        catch (error) {
            if (error instanceof StudioRequestError)
                error.requestKey = requestKey;
            throw error;
        }
    }
    async giveUpRequest(requestKey) {
        checkKey(requestKey);
        await this.#binding.verifyForWrite(requestKey);
        try {
            const response = await this.#client[callerRequest](`${pricingKeyPath(requestKey)}/give-up`, "POST");
            const status = pricingKeyStatus(response, this.#binding.release);
            if (status.state === "unrecorded")
                throw new StudioRequestError("Invalid Studio pricing give-up response.");
            return status;
        }
        catch (error) {
            writeError(error, requestKey, true);
        }
    }
    #handle(reference, requestId, { requestKey, previous } = {}) {
        const { release, verify } = this.#binding;
        const client = this.#client;
        const path = `${pricingRequests}/${reference}`;
        const status = async () => {
            const before = previous;
            await verify();
            // A POST alone cannot distinguish two resubmissions of the same source
            // on one release. The by-key route returns the full caller-owned status.
            if (requestKey && !before) {
                try {
                    const recorded = await this.#byKey(requestKey, requestId);
                    if (recorded?.reference !== reference)
                        throw new StudioRequestError("The pricing acknowledgement could not be verified against its key.", undefined, requestKey, "pricing_request_mismatch");
                    previous = observedStatus(before, previous, recorded);
                    return { ...previous };
                }
                catch (error) {
                    writeError(error, requestKey, true);
                }
            }
            const current = pricingStatus(await client[callerRequest](path + "/status"), release, requestId, reference);
            previous = observedStatus(before, previous, current);
            return { ...previous };
        };
        return Object.freeze({
            reference,
            status,
            async result() {
                const approval = await status();
                if (approval.state !== "admitted" || approval.run_status !== "approved")
                    throw new StudioRequestError("This request has no approved pricing result.", undefined, undefined, "pricing_result_unavailable", "read_only");
                return pricingResult(await client[callerRequest](`${path}/result?release_id=${release.id}`), approval);
            },
        });
    }
}
export function bindPricingWorkflow(client, releaseContractJson) {
    return new PricingWorkflow(client, releaseContractJson);
}
