// A version-1 bundle as the Python SDK stores it once read. The SDK verifies a version-1
// bundle against its content as validated: an entry left out takes its default, a block
// position written as a whole number is a fraction, and a block that says it has no
// review has no review entry. `storedBundle` writes a bundle that way, so the strict
// reading and the digest apply to the same form in both languages. It leaves a carried
// certified type exactly as written, because that entry has one form only, and leaves
// anything it cannot read for the strict reading to refuse.
import { markWireFloat, wireFloat } from "./canonical.js";
function record(value) {
    return !!value && typeof value === "object" && !Array.isArray(value);
}
/** A copy with defaults for the entries left out. Each number keeps its written form. */
function filled(value, defaults) {
    const copy = { ...defaults, ...value };
    for (const key of Object.keys(value))
        if (wireFloat(value, key))
            markWireFloat(copy, key);
    return copy;
}
function each(value, read) {
    return Array.isArray(value) ? value.map(read) : value;
}
function schema(value, field) {
    if (!record(value))
        return value;
    const data = filled(value, {
        type: "string",
        nullable: false,
        enum: [],
        format: null,
        properties: [],
        items: null,
        max_items: 50,
        ...(field ? { required: true } : {}),
    });
    data.properties = each(data.properties, (item) => schema(item, true));
    data.items = schema(data.items, false);
    return data;
}
const fields = (value) => each(value, (item) => schema(item, true));
function node(value) {
    if (!record(value))
        return value;
    const data = filled(value, {
        operation: null,
        bindings: {},
        equals: null,
        position: {},
    });
    if (record(data.position)) {
        const position = filled(data.position, { x: 0, y: 0 });
        // A position is always a fraction, however it was written.
        for (const axis of ["x", "y"]) {
            if (typeof position[axis] !== "number")
                continue;
            // A whole number has no minus zero, so one written -0 is stored as 0.0. JavaScript
            // reads that token as minus zero all the same; only a written -0.0 is one.
            if (Object.is(position[axis], -0) && !wireFloat(position, axis))
                position[axis] = 0;
            markWireFloat(position, axis);
        }
        data.position = position;
    }
    if (data.review === null)
        delete data.review;
    else if (record(data.review))
        data.review = filled(data.review, {
            expires_after_seconds: 3600,
            evidence_max_age_seconds: 86400,
        });
    if (record(data.bindings))
        data.bindings = Object.fromEntries(Object.entries(data.bindings).map(([name, binding]) => [
            name,
            record(binding) ? filled(binding, { path: [] }) : binding,
        ]));
    return data;
}
function workflow(value) {
    if (!record(value))
        return value;
    const data = filled(value, { schema_version: 1, description: "" });
    data.inputs = fields(data.inputs);
    data.nodes = each(data.nodes, node);
    data.edges = each(data.edges, (edge) => record(edge) ? filled(edge, { port: "next" }) : edge);
    return data;
}
function operation(value) {
    if (!record(value))
        return value;
    const data = filled(value, {
        schema_version: 1,
        description: "",
        fixture_cases: [],
    });
    data.inputs = fields(data.inputs);
    data.outputs = fields(data.outputs);
    data.fixture_cases = each(data.fixture_cases, (item) => record(item) ? filled(item, { response: null, error: null }) : item);
    return data;
}
/**
 * Return a version-1 bundle written as the SDK stores it. The bundle given is not
 * changed; values that have no default are shared with it.
 */
export function storedBundle(value) {
    if (!record(value))
        return value;
    const bundle = filled(value, { format: "workflow-studio.bundle", version: 1 });
    if (!record(bundle.content))
        return bundle;
    const content = filled(bundle.content, { tests: [] });
    content.workflow = workflow(content.workflow);
    content.operations = each(content.operations, operation);
    content.tests = each(content.tests, (item) => record(item) ? filled(item, { expected_fields: {}, reason: null }) : item);
    if (Object.hasOwn(content, "cases")) {
        content.cases = each(content.cases, (item) => record(item) ? filled(item, { form: null, inputs: null, expected: {} }) : item);
    }
    bundle.content = content;
    return bundle;
}
