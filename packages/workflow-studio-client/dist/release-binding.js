import { callerRequest } from "./application-paths.js";
import { StudioRequestError } from "./errors.js";
import { getVerifiedShape, invalidRelease, matches, parseReleaseDocument, prepareReleaseContract, releaseIdPattern, verifyReleaseContract, } from "./release-contract.js";
import { integer, object } from "./schema-wire.js";
const inactiveReasons = ["published", "suspended", "declined", "retired"];
/** Both bindings verify the frozen material once. Eligibility is always a fresh read. */
export function releaseBinding(client, source, verifyProtocol) {
    let contract;
    let shape;
    let verification;
    const fromText = typeof source === "string";
    if (fromText) {
        try {
            ({ contract, shape } = prepareReleaseContract(parseReleaseDocument(source)));
        }
        catch {
            throw invalidRelease();
        }
    }
    else {
        contract = source;
        shape = getVerifiedShape(contract);
    }
    const release = contract.release;
    async function verifyOnce() {
        if (fromText)
            await verifyReleaseContract(contract, shape);
        await verifyProtocol?.(contract);
    }
    const verify = () => (verification ??= verifyOnce());
    async function verifyForWrite(requestKey) {
        try {
            await verify();
        }
        catch {
            throw new StudioRequestError("Could not verify the pinned Studio release.", undefined, requestKey, "invalid_response", "not_sent");
        }
    }
    async function checkRelease() {
        await verify();
        const path = `/api/releases/${release.id}/eligibility?workflow_id=${release.workflow_id}`;
        const data = object(await client[callerRequest](path), "workflow_id release_id release_digest eligible reason replacement_id replacement_version");
        const none = data.replacement_id === null && data.replacement_version === null;
        const inactive = inactiveReasons.some((reason) => reason === data.reason);
        if (data.workflow_id !== release.workflow_id ||
            data.release_id !== release.id ||
            data.release_digest !== release.digest ||
            data.eligible !== (data.reason === "active") ||
            (!inactive && data.reason !== "active" && data.reason !== "pricing_source_unavailable") ||
            (!none &&
                (!inactive ||
                    !matches(data.replacement_id, releaseIdPattern) ||
                    data.replacement_id === release.id ||
                    data.replacement_version === release.version ||
                    !integer(data, "replacement_version", data.replacement_version, 1, Number.MAX_SAFE_INTEGER))))
            throw invalidRelease("Invalid eligibility for the pinned Studio release.");
        return data;
    }
    return { release, shape, verify, verifyForWrite, checkRelease };
}
