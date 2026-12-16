import { pricingReference } from "./application-paths.js";
import { StudioRequestError } from "./errors.js";
import { array, integer, matches, object } from "./schema-wire.js";
const otherStates = ["queued", "held", "in_review", "returned", "closed", "expired"];
export const sourceRequestId = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const runId = /^pr2-[a-f0-9]{32}$/;
const digest = /^[a-f0-9]{64}$/;
// The two versioned rule formats in pricing_result.SavedFinding.
const ruleId = "[a-z][a-z0-9_.-]{0,63}";
const version = "@[1-9][0-9]{0,15}";
const ruleVersion = new RegExp(`^(?:${ruleId}/${ruleId}${version}|${ruleId}${version}/${ruleId})$`);
const identityFields = "reference state workflow_id release_id release_digest request_id";
function invalid(code = "invalid_response") {
    throw new StudioRequestError("The pricing response could not be verified.", undefined, undefined, code, "read_only");
}
export function admissionReference(value) {
    const data = object(value, "state reference");
    if (data.state !== "being_admitted" || !matches(data.reference, pricingReference))
        invalid();
    return data.reference;
}
export function pricingStatus(value, release, requestId, reference) {
    const data = object(value);
    switch (data.state) {
        case "being_admitted":
            object(data, identityFields);
            break;
        case "refused":
            object(data, identityFields + " code");
            if (data.code !== "request_not_available" && data.code !== "source_wait_expired")
                invalid();
            break;
        case "admitted": {
            const approved = data.run_status === "approved";
            object(data, identityFields +
                " run_id existing run_status resubmission" +
                (approved ? " packet_digest" : ""));
            if (!matches(data.run_id, runId) ||
                typeof data.existing !== "boolean" ||
                !integer(data, "resubmission", data.resubmission, 0, Number.MAX_SAFE_INTEGER) ||
                (approved
                    ? !matches(data.packet_digest, digest)
                    : !otherStates.includes(data.run_status)))
                invalid();
            break;
        }
        default:
            invalid();
    }
    if (data.workflow_id !== release.workflow_id ||
        data.release_id !== release.id ||
        data.release_digest !== release.digest)
        invalid("pricing_release_mismatch");
    if (!matches(data.reference, pricingReference) || !matches(data.request_id, sourceRequestId))
        invalid();
    if ((reference !== undefined && data.reference !== reference) ||
        (requestId !== undefined && data.request_id !== requestId))
        invalid("pricing_request_mismatch");
    return { ...data };
}
export function pricingKeyStatus(value, release, requestId) {
    const { state } = object(value);
    if (state === "unrecorded" || state === "abandoned") {
        object(value, "state");
        return { state };
    }
    return pricingStatus(value, release, requestId);
}
function terminal(status) {
    return (status.state === "refused" ||
        (status.state === "admitted" &&
            ["approved", "returned", "closed", "expired"].includes(status.run_status)));
}
/** A reference resolves once. A later read cannot change which run a consumer records. */
function checkContinuation(previous, next) {
    if (previous.state === "being_admitted")
        return;
    if (next.state !== previous.state)
        invalid("pricing_request_mismatch");
    if (previous.state === "refused" && next.state === "refused" && previous.code !== next.code)
        invalid("pricing_request_mismatch");
    if (previous.state !== "admitted" || next.state !== "admitted")
        return;
    if (next.run_id !== previous.run_id ||
        next.resubmission !== previous.resubmission ||
        next.existing !== previous.existing ||
        (terminal(previous) && previous.run_status !== next.run_status))
        invalid("pricing_request_mismatch");
    if (previous.run_status === "approved" &&
        next.run_status === "approved" &&
        previous.packet_digest !== next.packet_digest)
        invalid("packet_digest_mismatch");
}
/** A request must advance from its starting observation. Overlapping reads can
 * finish out of order, so compare those two observations in the possible order. */
export function observedStatus(before, latest, incoming) {
    if (before)
        checkContinuation(before, incoming);
    if (!latest || latest === before)
        return incoming;
    if (incoming.state === "being_admitted" || terminal(latest)) {
        checkContinuation(incoming, latest);
        return latest;
    }
    checkContinuation(latest, incoming);
    return incoming;
}
export function pricingResult(value, approved) {
    const data = object(value, "request_id resubmission route approval_level findings packet_digest");
    if (!integer(data, "resubmission", data.resubmission, 0, Number.MAX_SAFE_INTEGER) ||
        data.request_id !== approved.request_id ||
        data.resubmission !== approved.resubmission)
        invalid("pricing_request_mismatch");
    if (data.packet_digest !== approved.packet_digest)
        invalid("packet_digest_mismatch");
    const approval_level = data.route === "senior-review" ? "senior" : "standard";
    if ((data.route !== "standard-review" &&
        data.route !== "senior-review" &&
        data.route !== "return-to-preparer") ||
        data.approval_level !== approval_level)
        invalid();
    // The approved projection contains only a rule version and its origin label.
    const findings = array(data.findings, 50).map((item) => {
        const { rule_version, label } = object(item, "rule_version label");
        if (!matches(rule_version, ruleVersion) ||
            (label !== "source" && label !== "AI-assisted"))
            invalid();
        return { rule_version, label };
    });
    return {
        request_id: approved.request_id,
        resubmission: approved.resubmission,
        route: data.route,
        approval_level,
        findings,
        packet_digest: approved.packet_digest,
    };
}
