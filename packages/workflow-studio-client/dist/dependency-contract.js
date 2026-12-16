import { sha256 } from "./canonical.js";
import { governingType, savedFields, TypeUnavailable, } from "./certified-types.js";
import { matches, object, requireValid, } from "./schema-wire.js";
export const releaseIdPattern = /^rel_[a-f0-9]{24}$/;
const financeWorkflows = ["finance-acr-business-v1", "finance-acr-demo-v1"];
/** Both protected Finance workflows: the original and the demo's pricing review. */
export function isFinanceWorkflow(id) {
    return typeof id === "string" && financeWorkflows.includes(id);
}
/**
 * What an approval lets a workflow save. A certified workflow saves what the reviewer
 * saw less its one labelled AI draft; whether a draft may be present comes from the
 * pinned graph and the governing type, never from the packet. A workflow that no type
 * governs keeps the exact-packet rule. `types` are the definitions known here besides
 * the built-in ones, such as the one a release carries. Returns undefined when the
 * packet does not fit the pinned review, or the workflow names a type not known here.
 */
export function approvedResult(spec, fields, origins, types = []) {
    let kind;
    try {
        kind = governingType(spec, types);
    }
    catch (error) {
        if (!(error instanceof TypeUnavailable))
            throw error;
        return undefined;
    }
    return kind ? savedFields(spec, kind, fields, origins) : { fields, origins };
}
/** Check the optional model evidence on a receipt: who answered, and with what status. */
export function modelReceipt(value, origin, payload) {
    const data = object(value, "status requested_model served_model");
    const name = /^[ -~]{1,120}$/;
    requireValid(["candidate", "refused", "unavailable"].includes(data.status) &&
        matches(data.requested_model, name) &&
        matches(data.served_model, name) &&
        origin === "ai_draft" &&
        (data.status === "candidate" || Object.keys(payload).length === 0));
}
// Bound the graph and check rule identities. No workflow embeds another (BU-06).
// A repeated digest contributes a hash check wherever its material occurs.
export class Dependencies {
    logic = new Map();
    logicIds = new Map();
    checks = [];
    nodes = 0;
    enter(nodes) {
        this.nodes += nodes;
        requireValid(this.nodes <= 60);
    }
    addLogic(frozen) {
        const { id, version, digest } = frozen;
        const identity = `${id}/${version}`;
        const retained = this.logic.get(digest);
        requireValid(!retained || (retained.id === id && retained.version === version));
        this.record(this.logicIds, identity, digest);
        this.logic.set(digest, frozen);
        this.checks.push({ digest, material: frozen.definition });
    }
    /** Hold content to the digest its pin claims, checked with the other digests. */
    expect(digest, material) {
        this.checks.push({ digest, material });
    }
    /** Take over the digest checks of content that was bounded on its own. */
    adopt(other) {
        this.checks.push(...other.checks);
    }
    async verifyDigests() {
        for (const { digest, material } of this.checks)
            requireValid((await sha256(material)) === digest);
    }
    record(identities, identity, digest) {
        const retained = identities.get(identity);
        requireValid(retained === undefined || retained === digest);
        identities.set(identity, digest);
    }
}
export function dependencyManifest(dependencies) {
    const ordered = (map) => [...map].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    const logic_digests = Object.fromEntries(ordered(dependencies.logic).map(([key, frozen]) => {
        const { id, version, definition } = frozen;
        const { evaluator, language, profile } = definition;
        return [key, { id, version, evaluator, language, profile }];
    }));
    return { logic_digests };
}
