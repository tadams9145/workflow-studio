import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  absWorkingDir: new URL("..", import.meta.url).pathname,
  entryPoints: ["./src/type-builder.ts"],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const binding = (source, field, path = []) => ({ source, field, path });
const reviewed = {
  open_changes: binding("read-context", "open_changes"),
  route: binding("check", "route"),
};
const node = (id, kind, bindings, properties) => ({
  id,
  label: id,
  kind,
  bindings,
  position: { x: 1, y: 1 },
  ...properties,
});
const rule = { id: "guideline", digest: "first", version: 1 };
const nodes = [
  node(
    "read-request",
    "operation",
    { request_id: binding("input", "request_id") },
    { operation: "pricing.read-request.v1" },
  ),
  node(
    "read-context",
    "operation",
    { agreement_id: binding("read-request", "agreement_id") },
    { operation: "pricing.read-context.v1" },
  ),
  node("check", "logic", {}, { logic: rule }),
  node("review", "review", reviewed, {
    review: { expires_after_seconds: 600 },
  }),
  node("save", "publish", reviewed),
];
const variant = {
  id: "pricing-desk",
  schema_version: 4,
  nodes,
  logic_definitions: { first: { ...rule, definition: {} } },
  edges: nodes.slice(1).map(({ id }, i) => ({
    source: nodes[i].id,
    target: id,
    port: id === "save" ? "approved" : "next",
  })),
};
const definition = {
  roles: nodes.map(({ id, kind, operation, logic }) => ({
    node: id,
    role: `role-${id}`,
    required: true,
    kind,
    operation,
    logic_id: logic?.id,
  })),
  variants: [variant],
};
const find = (spec, id) => spec.nodes.find((item) => item.id === id);
function draft(aliases = {}) {
  const spec = structuredClone(variant);
  const alias = (id) => aliases[id] ?? id;
  for (const step of spec.nodes) {
    step.id = alias(step.id);
    step.bindings = Object.fromEntries(
      Object.entries(step.bindings).map(([name, value]) => [
        name,
        { ...value, source: alias(value.source) },
      ]),
    );
  }
  spec.edges = spec.edges.map(({ source, target, port }) => ({
    source: alias(source),
    target: alias(target),
    port,
  }));
  return spec;
}

function assertConnected(spec) {
  assert.equal(new Set(spec.nodes.map(({ id }) => id)).size, nodes.length);
  const ids = new Map(
    ui
      .draftBlocks(definition, spec)
      .roles.map(({ role, node }) => [role.node, node.id]),
  );
  assert.deepEqual(
    new Set(spec.edges.map((edge) => JSON.stringify(edge))),
    new Set(
      variant.edges.map(({ source, target, port }) =>
        JSON.stringify({
          source: ids.get(source),
          target: ids.get(target),
          port,
        }),
      ),
    ),
  );
  for (const step of spec.nodes) {
    for (const slot of ui.mappingSlots(definition, spec, step.id)) {
      assert.equal(slot.matches, true, `${step.id}.${slot.name}`);
    }
  }
}

for (const request of ["fetch", "read-context"]) {
  test(`a reopened draft reconnects the missing context alias when the first block is ${request}`, () => {
    const spec = draft({ "read-request": request, "read-context": "ctx" });
    const missing = structuredClone(ui.removeBlock(spec, "ctx"));
    const restored = ui.addRoleBlock(definition, missing, "role-read-context");
    assert.ok(restored);
    assertConnected(restored);
    assert.equal(find(restored, "ctx").bindings.agreement_id.source, request);
    assert.deepEqual(find(restored, "review"), find(spec, "review"));
    assert.deepEqual(find(restored, "save"), find(spec, "save"));
    assert.equal(missing.nodes.length, 4);
  });
}

test("a missing role without surviving references gets a free ID when its default is taken", () => {
  const spec = draft({
    "read-request": "review-1",
    review: "sign",
    save: "review",
  });
  const restored = ui.addRoleBlock(
    definition,
    ui.removeBlock(spec, "sign"),
    "role-review",
  );
  assert.ok(restored);
  assertConnected(restored);
  assert.equal(find(restored, "review").kind, "publish");
});

test("the mounted editor recovers aliases, custom settings and pins for multiple removed roles", () => {
  const spec = draft({
    "read-request": "read-context",
    "read-context": "check",
    check: "review",
    review: "save",
    save: "read-request",
  });
  const policy = find(spec, "save");
  policy.label = "Senior review";
  policy.review.expires_after_seconds = 300;
  const pin = { ...rule, digest: "second", version: 2 };
  find(spec, "review").logic = pin;
  spec.logic_definitions = { second: { ...pin, definition: { inputs: [] } } };
  const removed = new Map();
  let current = spec;
  for (const role of definition.roles) {
    const item = ui
      .draftBlocks(definition, current)
      .roles.find((row) => row.role === role);
    current = ui.removeBlock(current, item.node.id, { role, removed });
  }
  assert.deepEqual(current.logic_definitions, {});
  assert.deepEqual(JSON.parse(JSON.stringify(current)).nodes, []);
  for (const index of [1, 3, 0, 4, 2]) {
    current = ui.addRoleBlock(
      definition,
      current,
      definition.roles[index].role,
      removed,
    );
    assert.ok(current);
  }
  assertConnected(current);
  assert.equal(removed.size, 0);
  for (const step of spec.nodes) assert.deepEqual(find(current, step.id), step);
  assert.deepEqual(current.logic_definitions, spec.logic_definitions);
});

test("an unrecorded rule uses its certified pin and reconnects only exact dangling slots", () => {
  const missing = ui.removeBlock(
    draft({ check: "custom-rule" }),
    "custom-rule",
  );
  const save = find(missing, "save");
  save.bindings.route = binding("read-request", "route");
  save.bindings.other = binding("custom-rule", "route", ["nested"]);
  const restored = ui.addRoleBlock(definition, missing, "role-check");
  assert.deepEqual(find(restored, "check").logic, rule);
  assert.equal(find(restored, "review").bindings.route.source, "check");
  assert.equal(find(missing, "review").bindings.route.source, "custom-rule");
  assert.deepEqual(find(restored, "save"), save);
});

test("conflicting alias evidence, deliberately removed fields and unrelated edits remain visible", () => {
  const missing = ui.removeBlock(draft({ "read-context": "ctx" }), "ctx");
  find(missing, "review").bindings.open_changes.source = "another";
  const save = find(missing, "save");
  delete save.bindings.route;
  save.bindings.auxiliary = binding("read-request", "extra");
  const restored = ui.addRoleBlock(definition, missing, "role-read-context");
  assert.ok(find(restored, "read-context"));
  assert.deepEqual(find(restored, "review"), find(missing, "review"));
  assert.deepEqual(find(restored, "save"), save);
  assert.equal(
    ui
      .mappingSlots(definition, restored, "save")
      .find((s) => s.name === "open_changes").matches,
    false,
  );
});

test("restoring a remembered role leaves an unrelated dangling edit for the analyst to address", () => {
  const spec = draft({ "read-context": "ctx" });
  delete find(spec, "review").bindings.open_changes;
  find(spec, "save").bindings.open_changes.source = "earlier";
  const removed = new Map();
  const role = definition.roles[1];
  const missing = ui.removeBlock(spec, "ctx", { role, removed });
  const restored = ui.addRoleBlock(definition, missing, role.role, removed);
  assert.deepEqual(find(restored, "save"), find(spec, "save"));
  assert.deepEqual(find(restored, "review"), find(spec, "review"));
});

test("every required role can be recovered after any permutation of the five block IDs", () => {
  function* orders(ids) {
    if (!ids.length) yield [];
    for (const first of ids) {
      for (const rest of orders(ids.filter((id) => id !== first)))
        yield [first, ...rest];
    }
  }
  let restorations = 0;
  for (const order of orders(nodes.map((item) => item.id))) {
    const spec = draft(
      Object.fromEntries(nodes.map((item, i) => [item.id, order[i]])),
    );
    for (const [i, role] of definition.roles.entries()) {
      const missing = ui.removeBlock(spec, order[i]);
      assertConnected(ui.addRoleBlock(definition, missing, role.role));
      restorations += 1;
      for (const [j, another] of definition.roles.entries()) {
        if (i === j) continue;
        const both = ui.removeBlock(missing, order[j]);
        const first = ui.addRoleBlock(definition, both, role.role);
        assertConnected(ui.addRoleBlock(definition, first, another.role));
        restorations += 1;
      }
    }
  }
  assert.equal(restorations, 3000);
});
