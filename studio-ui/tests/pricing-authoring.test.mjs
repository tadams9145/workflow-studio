import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  entryPoints: [
    new URL("../src/pricing-authoring.ts", import.meta.url).pathname,
  ],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const {
  PRICING_WORKFLOW_ID,
  addNextBlock,
  blockFact,
  openExits,
  connectBlocks,
  disconnectBlocks,
  emptyPricingWorkflow,
  moveBlocks,
  nodeRole,
  outputPorts,
  placeBlock,
  pricingPalette,
  removeBlock,
  splitIssues,
  summarySourceOptions,
  updateBlock,
} = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

// A compact copy of GET /api/pricing-review/blueprint: same IDs, kinds, ports
// and binding shapes as packages/workflow-studio-server/src/workflow_studio_server/pricing_demo.workflow(), fewer fields.
const field = (name, type = "string", properties = []) => ({
  name,
  type,
  nullable: false,
  enum: [],
  format: null,
  properties,
  items: null,
  max_items: 50,
  required: true,
});
const input = (path) => ({ source: "input", field: "dossier", path });
const fromRules = (name) => ({ source: "assess", field: name, path: [] });
const packet = { acr_id: fromRules("acr_id"), route: fromRules("route") };
const node = (id, kind, label, extra = {}) => ({
  id,
  kind,
  label,
  operation: null,
  bindings: {},
  equals: null,
  position: { x: 0, y: 0 },
  ...extra,
});
const blueprint = {
  workflow: {
    schema_version: 3,
    id: "finance-acr-demo-v1",
    name: "Pricing change review",
    description: "Synthetic.",
    inputs: [
      field("generation", "integer"),
      field("dossier", "object", [
        field("acr_id"),
        field("agreement_id"),
        field("revision", "integer"),
        field("opa_status"),
      ]),
    ],
    example_input: { generation: 1, dossier: { acr_id: "ACR-1" } },
    nodes: [
      node("opa", "condition", "Is an OPA in flight?", {
        bindings: { value: input(["opa_status"]) },
        equals: "in_flight",
      }),
      node("opa-in-flight", "operation", "Check in-flight OPA", {
        operation: "finance.acr.business.opa-in-flight.v1",
        bindings: { dossier: input([]) },
      }),
      node("assess", "operation", "Evaluate cited changes", {
        operation: "finance.acr.business.assess.v1",
        bindings: { dossier: input([]) },
      }),
      node("summary", "operation", "Draft a request summary", {
        operation: "model.summary.v1",
        bindings: {
          description: input(["acr_id"]),
          customer_name: input(["agreement_id"]),
        },
      }),
      node("review", "review", "Review the exact proposal", {
        bindings: packet,
        review: { expires_after_seconds: 3600, evidence_max_age_seconds: 1800 },
      }),
      node("publish", "publish", "Publish the approved proposal", {
        bindings: packet,
      }),
    ],
    edges: [
      { source: "opa", target: "opa-in-flight", port: "yes" },
      { source: "opa", target: "assess", port: "no" },
      { source: "opa-in-flight", target: "assess", port: "next" },
      { source: "assess", target: "summary", port: "next" },
      { source: "review", target: "publish", port: "approved" },
      { source: "summary", target: "review", port: "next" },
    ],
  },
  cases: [],
};
const operation = (id, label, connection = "synthetic-fixture") => ({
  operation: { id, label, connection, inputs: [], outputs: [] },
});
const catalog = [
  {
    ...operation("finance.acr.business.assess.v1", "Evaluate"),
    status: "approved",
  },
  {
    ...operation("finance.acr.business.opa-in-flight.v1", "OPA"),
    status: "approved",
  },
  {
    ...operation("model.summary.v1", "Draft service brief", "scripted-model"),
    status: "approved",
  },
  { ...operation("analyst.lookup.v1", "My lookup"), status: "draft" },
  {
    ...operation("other.approved.v1", "Approved elsewhere"),
    status: "approved",
  },
];

const palette = pricingPalette(blueprint, catalog);
const entry = (role) => palette.find((item) => item.role === role);
let counter = 0;
const place = (spec, role, id = `block-${++counter}`) =>
  placeBlock(spec, blueprint, entry(role), id);
const full = () =>
  ["condition", "in_flight", "rules", "summary", "review", "save"].reduce(
    (spec, role) => place(spec, role, `n-${role}`),
    emptyPricingWorkflow(blueprint),
  );

test("the pricing canvas starts empty with the blueprint's inputs and example", () => {
  const spec = emptyPricingWorkflow(blueprint);
  assert.equal(PRICING_WORKFLOW_ID, "finance-acr-demo-v1");
  assert.equal(spec.id, blueprint.workflow.id);
  assert.equal(spec.schema_version, 3);
  assert.deepEqual(spec.inputs, blueprint.workflow.inputs);
  assert.deepEqual(spec.example_input, blueprint.workflow.example_input);
  assert.deepEqual(spec.nodes, []);
  assert.deepEqual(spec.edges, []);
  assert.notEqual(spec.inputs, blueprint.workflow.inputs, "copied, not shared");
});

test("the palette offers six plain blocks and no custom logic, subworkflow or extension", () => {
  const roles = palette.filter((item) => item.role).map((item) => item.role);
  assert.deepEqual(roles, [
    "condition",
    "in_flight",
    "rules",
    "summary",
    "review",
    "save",
  ]);
  for (const item of palette) {
    assert.doesNotMatch(item.label, /\.v1|finance\.acr|model\.summary/);
    assert.ok(!["logic", "subworkflow", "extension"].includes(item.kind));
  }
  assert.ok(entry("summary").optional);
  assert.ok(palette.filter((i) => i.role).every((i) => i.available));
});

test("catalog approval state gates the approved operations", () => {
  const pending = catalog.map((item) =>
    item.operation.id === "finance.acr.business.assess.v1"
      ? { ...item, status: "draft" }
      : item,
  );
  const rules = pricingPalette(blueprint, pending).find(
    (i) => i.role === "rules",
  );
  assert.equal(rules.available, false);
  assert.match(rules.status, /release owner/i);
  const missing = pricingPalette(
    blueprint,
    catalog.filter((item) => item.operation.id !== "model.summary.v1"),
  ).find((i) => i.role === "summary");
  assert.equal(missing.available, false);
});

test("an analyst-registered operation is listed as theirs and stays placeable for the server to judge", () => {
  const registered = palette.filter((item) => !item.role);
  assert.deepEqual(
    registered.map((item) => [item.operation, item.available]),
    [["analyst.lookup.v1", true]],
  );
  assert.match(registered[0].status, /release owner/i);
  const spec = placeBlock(
    emptyPricingWorkflow(blueprint),
    blueprint,
    registered[0],
    "mine",
  );
  assert.equal(spec.nodes[0].operation, "analyst.lookup.v1");
  assert.equal(nodeRole(spec.nodes[0], blueprint), null);
  assert.deepEqual(outputPorts(spec.nodes[0], blueprint), ["next"]);
});

test("placed blocks get the caller's IDs and blueprint settings bound to placed blocks", () => {
  const spec = full();
  assert.deepEqual(
    spec.nodes.map((n) => n.id),
    [
      "n-condition",
      "n-in_flight",
      "n-rules",
      "n-summary",
      "n-review",
      "n-save",
    ],
  );
  const byId = Object.fromEntries(spec.nodes.map((n) => [n.id, n]));
  assert.equal(byId["n-condition"].equals, "in_flight");
  assert.deepEqual(byId["n-condition"].bindings.value, input(["opa_status"]));
  assert.equal(byId["n-rules"].operation, "finance.acr.business.assess.v1");
  assert.deepEqual(byId["n-review"].bindings.route, {
    source: "n-rules",
    field: "route",
    path: [],
  });
  assert.deepEqual(byId["n-save"].bindings.acr_id.source, "n-rules");
  assert.deepEqual(byId["n-review"].review, {
    expires_after_seconds: 3600,
    evidence_max_age_seconds: 1800,
  });
  assert.equal(
    new Set(spec.nodes.map((n) => `${n.position.x},${n.position.y}`)).size,
    6,
  );
  assert.deepEqual(spec.edges, []);
});

test("a placed block lands where the blueprint draws its role, and never on another block", () => {
  const drawn = {
    opa: { x: 60, y: 250 },
    "opa-in-flight": { x: 350, y: 60 },
    assess: { x: 640, y: 250 },
    summary: { x: 925, y: 250 },
    review: { x: 1210, y: 250 },
    publish: { x: 1495, y: 250 },
  };
  const positioned = {
    ...blueprint,
    workflow: {
      ...blueprint.workflow,
      nodes: blueprint.workflow.nodes.map((n) => ({
        ...n,
        position: drawn[n.id],
      })),
    },
  };
  const entries = pricingPalette(positioned, catalog);
  const at = (role) => entries.find((item) => item.role === role);
  // Added in an order unlike the flow's, each block still takes its drawn place.
  let spec = emptyPricingWorkflow(positioned);
  for (const [role, id] of [
    ["save", "s"],
    ["condition", "c"],
    ["review", "r"],
    ["in_flight", "f"],
    ["rules", "a"],
    ["summary", "m"],
  ])
    spec = placeBlock(spec, positioned, at(role), id);
  assert.deepEqual(
    Object.fromEntries(spec.nodes.map((n) => [n.id, n.position])),
    {
      s: drawn.publish,
      c: drawn.opa,
      r: drawn.review,
      f: drawn["opa-in-flight"],
      a: drawn.assess,
      m: drawn.summary,
    },
  );
  // A second Review and a registered operation each get a clear place of their own.
  spec = placeBlock(spec, positioned, at("review"), "r2");
  spec = placeBlock(
    spec,
    positioned,
    entries.find((item) => !item.role),
    "mine",
  );
  const apart = (a, b) =>
    Math.abs(a.x - b.x) >= 248 || Math.abs(a.y - b.y) >= 96;
  for (const a of spec.nodes)
    for (const b of spec.nodes)
      if (a.id < b.id)
        assert.ok(apart(a.position, b.position), `${a.id} overlaps ${b.id}`);
  for (const { position } of spec.nodes)
    assert.ok(
      Number.isInteger(position.x) && Number.isInteger(position.y),
      "whole numbers",
    );
  // A position the caller gives is used as it is.
  const exact = placeBlock(
    emptyPricingWorkflow(positioned),
    positioned,
    at("rules"),
    "x",
    { x: 5, y: 7 },
  );
  assert.deepEqual(exact.nodes[0].position, { x: 5, y: 7 });
});

test("each block states one fact about itself in plain words", () => {
  const spec = full();
  const byRole = Object.fromEntries(
    spec.nodes.map((n) => [nodeRole(n, blueprint), n]),
  );
  const fact = (role) => blockFact(byRole[role], role);
  assert.equal(fact("condition"), "Checks Opa status");
  assert.equal(fact("in_flight"), "Reads the request");
  assert.equal(fact("rules"), "Reads the request");
  assert.equal(fact("summary"), "Reads 2 request fields");
  assert.equal(fact("review"), "Decision window 60 min");
  assert.equal(fact("save"), "Saves 2 fields");
  const shorter = updateBlock(spec, blueprint, "n-review", {
    expiresMinutes: 30,
  });
  assert.equal(
    blockFact(
      shorter.nodes.find((n) => n.id === "n-review"),
      "review",
    ),
    "Decision window 30 min",
  );
  const mine = placeBlock(
    emptyPricingWorkflow(blueprint),
    blueprint,
    palette.find((item) => !item.role),
    "mine",
  ).nodes[0];
  assert.equal(blockFact(mine, null), "Registered operation");
  for (const role of Object.keys(byRole))
    assert.doesNotMatch(fact(role), /\.v1|finance\.acr|block-|[{}]/);
});

test("blocks placed before their source rebind when the source arrives and after it leaves", () => {
  let spec = place(emptyPricingWorkflow(blueprint), "review", "r1");
  assert.equal(spec.nodes[0].bindings.route.source, "assess");
  spec = place(spec, "rules", "rules-1");
  assert.equal(spec.nodes[0].bindings.route.source, "rules-1");
  spec = removeBlock(spec, blueprint, "rules-1");
  assert.equal(spec.nodes[0].bindings.route.source, "assess");
});

test("ports come from the blueprint's edges", () => {
  const spec = full();
  const ports = Object.fromEntries(
    spec.nodes.map((n) => [nodeRole(n, blueprint), outputPorts(n, blueprint)]),
  );
  assert.deepEqual(ports, {
    condition: ["yes", "no"],
    in_flight: ["next"],
    rules: ["next"],
    summary: ["next"],
    review: ["approved"],
    save: [],
  });
});

test("connections follow the analyst, including ones the server will refuse", () => {
  let spec = full();
  spec = connectBlocks(spec, blueprint, "n-summary", "next", "n-rules");
  spec = connectBlocks(spec, blueprint, "n-summary", "next", "n-rules");
  assert.deepEqual(spec.edges, [
    { source: "n-summary", target: "n-rules", port: "next" },
  ]);
  spec = connectBlocks(spec, blueprint, "n-rules", "next", "n-condition");
  assert.equal(spec.edges.length, 2, "loops are left to the server");
  assert.throws(
    () => connectBlocks(spec, blueprint, "n-save", "next", "n-rules"),
    /cannot start a connection/,
  );
  assert.throws(
    () => connectBlocks(spec, blueprint, "n-condition", "approved", "n-rules"),
    /cannot start a connection/,
  );
  spec = disconnectBlocks(spec, spec.edges[0]);
  assert.deepEqual(spec.edges, [
    { source: "n-rules", target: "n-condition", port: "next" },
  ]);
  spec = removeBlock(spec, blueprint, "n-condition");
  assert.deepEqual(spec.edges, []);
  assert.equal(spec.nodes.length, 5);
});

test("only names and the decision window are settings; the summary reads what the blueprint says", () => {
  let spec = full();
  const blueprintSummary = blueprint.workflow.nodes.find(
    (n) => n.id === "summary",
  );
  spec = updateBlock(spec, blueprint, "n-summary", {
    label: "Summarise the request",
  });
  spec = updateBlock(spec, blueprint, "n-review", { expiresMinutes: 30 });
  spec = moveBlocks(spec, { "n-save": { x: 900, y: 40 } });
  const byId = Object.fromEntries(spec.nodes.map((n) => [n.id, n]));
  assert.equal(byId["n-summary"].label, "Summarise the request");
  assert.deepEqual(byId["n-summary"].bindings, blueprintSummary.bindings);
  assert.equal(byId["n-review"].review.expires_after_seconds, 1800);
  assert.equal(byId["n-review"].review.evidence_max_age_seconds, 1800);
  assert.deepEqual(byId["n-save"].position, { x: 900, y: 40 });
  // The server refuses any other summary input (pricing_block_settings), so none is offered.
  assert.equal(summarySourceOptions, undefined);
  assert.throws(
    () =>
      updateBlock(spec, blueprint, "n-summary", {
        sources: { description: "agreement_id" },
      }),
    /set by the pricing review/,
  );
  // Same bounds as the server's review policy: 60 to 86,400 seconds.
  for (const minutes of [1, 1440])
    assert.equal(
      updateBlock(spec, blueprint, "n-review", {
        expiresMinutes: minutes,
      }).nodes.find((n) => n.id === "n-review").review.expires_after_seconds,
      minutes * 60,
    );
  for (const minutes of [0, 1441, 1.5])
    assert.throws(
      () =>
        updateBlock(spec, blueprint, "n-review", { expiresMinutes: minutes }),
      /1 to 1440/,
    );
  assert.throws(
    () => updateBlock(spec, blueprint, "n-rules", { label: "  " }),
    /Enter a block name/,
  );
  assert.deepEqual(Object.keys(byId["n-review"]).sort(), [
    "bindings",
    "equals",
    "id",
    "kind",
    "label",
    "operation",
    "position",
    "review",
  ]);
});

test("server issues land on their block; the rest become form feedback", () => {
  const spec = full();
  const issues = [
    { code: "a", message: "On summary", node_id: "n-summary", field: null },
    { code: "b", message: "Second", node_id: "n-summary", field: null },
    { code: "c", message: "Missing rules", node_id: null, field: null },
    { code: "d", message: "Gone", node_id: "removed", field: null },
  ];
  const { byNode, form } = splitIssues(issues, spec);
  assert.deepEqual(
    byNode.get("n-summary").map((i) => i.code),
    ["a", "b"],
  );
  assert.deepEqual(
    form.map((i) => i.code),
    ["c", "d"],
  );
});

test("a block's open exits are the ways out that lead nowhere yet", () => {
  let spec = full();
  const condition = () => spec.nodes.find((n) => n.id === "n-condition");
  assert.deepEqual(openExits(condition(), spec, blueprint), ["yes", "no"]);
  spec = connectBlocks(spec, blueprint, "n-condition", "yes", "n-in_flight");
  assert.deepEqual(openExits(condition(), spec, blueprint), ["no"]);
  spec = connectBlocks(spec, blueprint, "n-condition", "no", "n-rules");
  assert.deepEqual(openExits(condition(), spec, blueprint), []);
  // A saved result ends the review: it has no way out to continue from.
  const save = spec.nodes.find((n) => n.id === "n-save");
  assert.deepEqual(openExits(save, spec, blueprint), []);
});

test("adding the next block places it and connects the chosen exit to it in one change", () => {
  const start = place(emptyPricingWorkflow(blueprint), "condition", "c1");
  const next = addNextBlock(start, blueprint, entry("in_flight"), "f1", "c1", "yes");
  assert.deepEqual(
    next.nodes.map((n) => n.id),
    ["c1", "f1"],
  );
  assert.deepEqual(next.edges, [{ source: "c1", port: "yes", target: "f1" }]);
  // It lands where a block added from the palette would.
  assert.deepEqual(
    next.nodes[1].position,
    place(start, "in_flight", "f1").nodes[1].position,
  );
  assert.equal(start.nodes.length, 1, "the draft it started from is untouched");
  // A connection the review will refuse is still made, for the server to refuse.
  const odd = addNextBlock(start, blueprint, entry("save"), "s1", "c1", "no");
  assert.deepEqual(odd.edges, [{ source: "c1", port: "no", target: "s1" }]);
  // An exit the block does not have adds nothing.
  assert.throws(() =>
    addNextBlock(start, blueprint, entry("rules"), "r1", "c1", "approved"),
  );
});
