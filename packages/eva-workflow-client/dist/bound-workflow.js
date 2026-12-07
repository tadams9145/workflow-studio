import { canonicalJson, compactWireJson, parseWireJson } from "./canonical.js";
import { approvedResult } from "./dependency-contract.js";
import { invalidRequest, StudioRequestError } from "./errors.js";
import { iterateEventPages } from "./events.js";
import { observe, settled, StudioWaitTimeout, watchSnapshots, } from "./observation.js";
import { checkPayload, childOutputFields, getVerifiedShape, invalidRelease, matches, parseReleaseDocument, PayloadError, prepareReleaseContract, verifyReleaseContract, } from "./release-contract.js";
import { jsonData } from "./wire.js";
import { logicFieldList } from "./schema-wire.js";
const runIdPattern = /^run_[a-f0-9]{24}$/;
const requestKeyPattern = /^[A-Za-z0-9_-]{8,80}$/;
export function bindWorkflow(client, source) {
    let contract;
    let shape;
    let verification;
    if (typeof source === "string") {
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
        verification = Promise.resolve(contract);
    }
    const release = contract.release;
    const verify = () => (verification ??= verifyReleaseContract(contract, shape));
    function validateInputs(inputs) {
        try {
            jsonData(inputs);
            const snapshot = parseWireJson(compactWireJson(inputs));
            checkPayload(release.material.spec.inputs, snapshot);
            return snapshot;
        }
        catch (error) {
            const field = error instanceof PayloadError ? error.field : undefined;
            throw new StudioRequestError("Inputs do not match the pinned workflow contract.", undefined, undefined, "invalid_inputs", "not_sent", field);
        }
    }
    async function verifyRun(run, runId, signal) {
        if (run.id !== runId ||
            run.release_id !== release.id ||
            run.release_digest !== release.digest ||
            run.version !== release.version ||
            run.workflow_name !== release.material.spec.name)
            throw invalidRelease("The Studio run did not match the pinned release.");
        try {
            checkPayload(release.material.spec.inputs, run.inputs);
            if (!shape.review &&
                (run.approval ||
                    run.status === "awaiting_review" ||
                    run.status === "rejected"))
                throw new PayloadError();
            if (!run.result)
                return run;
            const publishNodes = Object.entries(run.receipts).filter(([, receipt]) => receipt === run.result.receipt_id);
            const publish = publishNodes[0]?.[0];
            const fields = shape.publishes.get(publish);
            if (publishNodes.length !== 1 ||
                !fields ||
                [...shape.publishes.keys()].filter((node) => Object.hasOwn(run.receipts, node)).length !== 1)
                throw new PayloadError();
            const last = run.steps.at(-1);
            if (last?.node_id !== publish ||
                last.status !== "completed" ||
                last.receipt_id !== run.result.receipt_id ||
                Object.keys(run.result.fields).length === 0)
                throw new PayloadError();
            checkPayload(fields, run.result.fields);
        }
        catch {
            throw invalidRelease("The Studio run did not match the pinned workflow schema.");
        }
        if (shape.review) {
            if (run.result.review !== "approved" ||
                run.approval?.status !== "approved" ||
                !Object.hasOwn(run.receipts, shape.review.id))
                throw invalidRelease("The Studio result did not match the required approval.");
            const saved = await client.getReview(run.approval.review_id, signal);
            const packet = saved.packet;
            // A certified workflow saves what was reviewed less its labelled AI draft. The
            // type is the one the release carries, or a built-in one for a reserved ID.
            const approved = approvedResult(release.material.spec, packet.fields, packet.origins, shape.types);
            if (!approved ||
                saved.status !== "approved" ||
                saved.packet_digest !== run.approval.packet_digest ||
                packet.run_id !== run.id ||
                packet.workflow_id !== release.workflow_id ||
                packet.release_id !== release.id ||
                packet.release_digest !== release.digest ||
                packet.node_id !== shape.review.id ||
                canonicalJson(approved.fields) !== canonicalJson(run.result.fields) ||
                canonicalJson(approved.origins) !== canonicalJson(run.result.origins))
                throw invalidRelease("The Studio result did not match the recorded approval.");
        }
        else if (run.result.review !== "pending") {
            throw invalidRelease("The Studio result did not match the pinned workflow review policy.");
        }
        return run;
    }
    function verifyDependencyReceipt(receipt) {
        const spec = release.material.spec;
        const node = spec.nodes.find(({ id }) => id === receipt.node_id);
        const matchesPin = (first, second) => first === undefined || second === undefined
            ? first === second
            : canonicalJson(first) === canonicalJson(second);
        try {
            if (!matchesPin(node?.logic, receipt.logic?.pin) ||
                !matchesPin(node?.extension, receipt.extension?.pin))
                throw new PayloadError();
            if (receipt.logic) {
                const definition = spec.logic_definitions?.[receipt.logic.pin.digest]?.definition;
                if (definition?.evaluator !== receipt.logic.evaluator)
                    throw new PayloadError();
                if (!receipt.logic.error)
                    checkPayload(logicFieldList(definition.output_fields), receipt.payload);
            }
            if (receipt.extension) {
                const extension = spec.extensions?.[receipt.extension.pin.digest];
                if (extension?.kind !== receipt.extension.kind)
                    throw new PayloadError();
                checkPayload(logicFieldList(extension.outputs), receipt.payload);
            }
            if (node?.child || receipt.child) {
                const pin = node?.child;
                const child = receipt.child;
                if (!pin ||
                    !child ||
                    pin.release_id !== child.release_id ||
                    pin.release_digest !== child.release_digest)
                    throw new PayloadError();
                const material = spec.child_releases?.[pin.release_digest];
                if (!material)
                    throw new PayloadError();
                checkPayload(childOutputFields(material), receipt.payload);
            }
        }
        catch {
            throw invalidRelease("The Studio dependency evidence did not match the pinned definition.");
        }
    }
    function reopen(runId) {
        if (!matches(runId, runIdPattern))
            throw invalidRequest("Invalid Studio run identifier.");
        async function inspect(signal) {
            await verify();
            return verifyRun(await client.inspect(runId, signal), runId, signal);
        }
        async function getEvents(options) {
            await verify();
            const page = await client.getRunEvents(runId, options);
            if (page.release_id !== release.id ||
                page.release_digest !== release.digest)
                throw invalidRelease("The Studio events did not match the pinned release.");
            return page;
        }
        return Object.freeze({
            id: runId,
            inspect,
            getEvents,
            async getChildren(signal) {
                await verify();
                const children = await client.getRunChildren(runId, signal);
                const nodes = release.material.spec.nodes;
                if (children.some((child) => {
                    const pin = nodes.find((node) => node.id === child.node_id)?.child;
                    return (pin?.release_id !== child.release_id ||
                        pin.release_digest !== child.release_digest);
                }))
                    throw invalidRelease("The Studio child runs did not match the pinned release.");
                return children;
            },
            eventPages: (options) => iterateEventPages(getEvents, options),
            async observe(options) {
                for await (const run of watchSnapshots(runId, inspect, options)) {
                    if (!settled(run))
                        continue;
                    switch (run.status) {
                        case "completed":
                            return {
                                state: run.status,
                                run: run,
                                fields: run.result.fields,
                                approved: run.result.review === "approved",
                            };
                        case "awaiting_review":
                        case "rejected":
                        case "blocked":
                            return {
                                state: run.status,
                                run,
                                approved: false,
                            };
                    }
                }
                throw new StudioWaitTimeout(runId);
            },
            async trace({ receiptId, ...options } = {}) {
                const run = await observe(runId, options.signal, () => inspect(options.signal));
                const selected = receiptId ??
                    run.result?.receipt_id ??
                    [...run.steps].reverse().find((step) => step.receipt_id)?.receipt_id;
                if (selected === undefined)
                    return { receipts: [], truncated: false, cycles: [] };
                if (!Object.values(run.receipts).includes(selected))
                    throw invalidRequest("Choose a receipt from this run.");
                const trace = await client.traceEvidence(runId, selected, options);
                const result = trace.receipts[0];
                if (trace.receipts.some((receipt) => receipt.run_id !== runId ||
                    receipt.release_digest !== release.digest ||
                    run.receipts[receipt.node_id] !== receipt.id) ||
                    (run.result?.receipt_id === selected &&
                        (!result ||
                            result.operation_id !== "publish" ||
                            canonicalJson(result.payload) !==
                                canonicalJson(run.result.fields))))
                    throw invalidRelease("The Studio evidence did not match the pinned run and release.");
                trace.receipts.forEach(verifyDependencyReceipt);
                return trace;
            },
        });
    }
    return Object.freeze({
        validateInputs,
        async submit(inputs, options) {
            const { requestKey, recovery } = options ?? {};
            if (!matches(requestKey, requestKeyPattern))
                throw invalidRequest("Invalid Studio request key.");
            let snapshot;
            try {
                snapshot = validateInputs(inputs);
                await verify();
            }
            catch (error) {
                if (!(error instanceof StudioRequestError))
                    throw error;
                throw new StudioRequestError(error.message, error.statusCode, requestKey, error.code, "not_sent", error.field, error.nodeId);
            }
            const run = await client.submitRun(release.id, snapshot, requestKey, { recovery });
            try {
                await verifyRun(run, run.id);
            }
            catch (error) {
                throw new StudioRequestError("Studio admission could not be verified. Inspect history before retrying.", error instanceof StudioRequestError ? error.statusCode : undefined, requestKey, error instanceof StudioRequestError ? error.code : "invalid_response", "unknown");
            }
            return reopen(run.id);
        },
        reopen,
    });
}
