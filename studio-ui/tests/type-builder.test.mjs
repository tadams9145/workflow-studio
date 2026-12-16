// The blocks of a typed draft, and which optional blocks an author may add or remove.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `export * from "./src/type-builder.ts";`,
    resolveDir: root,
    loader: "ts",
  },
  absWorkingDir: root,
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  logLevel: "silent",
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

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
const role = (name, nodeId, label, kind, more = {}) => ({
  role: name,
  node: nodeId,
  label,
  detail: `The ${label} block.`,
  kind,
  operation: null,
  logic_id: null,
  required: true,
  ai_draft: false,
  connect: "",
  draft_use: "",
  ...more,
});
const variant = (nodes) => ({
  schema_version: 4,
  id: "ticket-review",
  name: "Ticket review",
  description: "",
  inputs: [{ name: "age_minutes", type: "integer" }],
  example_input: { age_minutes: 10 },
  nodes,
  edges: nodes.slice(1).map((n, i) => ({
    source: nodes[i].id,
    target: n.id,
    port: n.kind === "publish" ? "approved" : "next",
  })),
});
const rule = node("calculate", "logic", "Choose support queue", {
  logic: { id: "choose-support-queue", version: 1, digest: "d".repeat(64) },
});
const summary = node("summary", "operation", "Draft a ticket summary", {
  operation: "model.ticket-brief.v1",
});
const review = node("review", "review", "Review proposal");
const save = node("publish", "publish", "Publish result");
const pin = { id: "ticket-review", version: 1, digest: "a".repeat(64) };
const definition = {
  schema_version: 1,
  id: "ticket-review",
  version: 1,
  label: "Ticket review",
  noun: "ticket review",
  description: "",
  workflow_id: null,
  code_prefix: "type",
  roles: [
    role("rule", "calculate", "Queue rule", "logic", { logic_id: "choose-support-queue" }),
    role("summary", "summary", "AI summary", "operation", {
      operation: "model.ticket-brief.v1",
      required: false,
      ai_draft: true,
    }),
    role("review", "review", "Review", "review"),
    role("save", "publish", "Save result", "publish"),
  ],
  variants: [variant([rule, summary, review, save]), variant([rule, review, save])],
};
const draft = (nodes, extra = {}) => ({
  ...variant(nodes),
  id: "ticket-desk",
  name: "Ticket desk",
  certified_type: pin,
  ...extra,
});

test("a role's label carries (draft) for an AI draft block", () => {
  assert.deepEqual(
    definition.roles.map((item) => ui.roleLabel(item)),
    ["Queue rule", "AI summary (draft)", "Review", "Save result"],
  );
});

test("the optional roles and the sets of them the type accepts", () => {
  assert.deepEqual(ui.optionalRoles(definition).map((item) => item.role), ["summary"]);
  assert.equal(ui.variantFor(definition, ["summary"]), definition.variants[0]);
  assert.equal(ui.variantFor(definition, []), definition.variants[1]);
  // A required role is not an optional choice, and an unknown name matches nothing.
  assert.equal(ui.variantFor(definition, ["rule"]), undefined);
  assert.equal(ui.variantFor(definition, ["summary", "summary"]), undefined);
  assert.equal(ui.variantFor(definition, ["other"]), undefined);
  assert.deepEqual(ui.startingOptional(definition), ["summary"]);
});

test("each block of a draft is matched to its role, and blocks of no role are listed", () => {
  const extra = node("note", "operation", "Notes", { operation: "other.v1" });
  const rows = ui.draftBlocks(definition, draft([rule, summary, review, save, extra]));
  assert.deepEqual(
    rows.roles.map((row) => [row.role.role, row.node?.label ?? null]),
    [
      ["rule", "Choose support queue"],
      ["summary", "Draft a ticket summary"],
      ["review", "Review proposal"],
      ["save", "Publish result"],
    ],
  );
  assert.deepEqual(rows.others.map((item) => item.id), ["note"]);
  // A block with another ID is matched by what it does, as the server matches it.
  const renamed = { ...rule, id: "rule-1" };
  const matched = ui.draftBlocks(definition, draft([renamed, review, save]));
  assert.equal(matched.roles[0].node?.id, "rule-1");
  assert.equal(matched.roles[1].node, undefined);
  assert.deepEqual(matched.others, []);
});

test("an optional block may be added or removed only where an accepted variant results", () => {
  const full = draft([rule, summary, review, save]);
  const without = draft([rule, review, save]);
  assert.deepEqual(ui.optionalChanges(definition, full), [
    { role: definition.roles[1], present: true, allowed: true },
  ]);
  assert.deepEqual(ui.optionalChanges(definition, without), [
    { role: definition.roles[1], present: false, allowed: true },
  ]);
  // A draft missing a required block fits no variant, so no change is offered there.
  const broken = draft([summary, review, save]);
  assert.deepEqual(ui.optionalChanges(definition, broken), [
    { role: definition.roles[1], present: true, allowed: false },
  ]);
  // A type with a single variant offers no change.
  const single = { ...definition, variants: [definition.variants[0]] };
  assert.equal(ui.optionalChanges(single, full)[0].allowed, false);
});

test("changing the optional blocks keeps the draft's identity, pin and block names", () => {
  const named = { ...rule, label: "Pick the queue" };
  const before = draft([named, summary, review, save], { description: "Mine" });
  const after = ui.withOptional(definition, before, []);
  assert.deepEqual(after.nodes.map((item) => item.id), ["calculate", "review", "publish"]);
  assert.equal(after.nodes[0].label, "Pick the queue");
  assert.deepEqual(
    [after.id, after.name, after.description, after.certified_type],
    ["ticket-desk", "Ticket desk", "Mine", pin],
  );
  assert.deepEqual(after.edges, definition.variants[1].edges);
  // The variant itself is not changed by the copy.
  after.nodes[0].label = "Changed";
  assert.equal(definition.variants[1].nodes[0].label, "Choose support queue");
  // Back again, the AI draft block comes from the variant.
  const restored = ui.withOptional(definition, after, ["summary"]);
  assert.equal(restored.nodes.find((item) => item.id === "summary").label, "Draft a ticket summary");
  assert.equal(ui.withOptional(definition, before, ["rule"]), null);
});

test("the server's problems are placed beside the block they name, the rest with the workflow", () => {
  const issues = [
    { code: "type_block_settings", message: "Rule settings.", node_id: "calculate" },
    { code: "type_block_missing", message: "No Review block." },
    { code: "type_custom", message: "Remove Notes.", node_id: "note" },
    { code: "type_custom", message: "Unknown block.", node_id: "gone" },
  ];
  const placed = ui.placeIssues(issues, ["calculate", "review", "note"]);
  assert.deepEqual(placed.byNode.get("calculate"), [issues[0]]);
  assert.deepEqual(placed.byNode.get("note"), [issues[2]]);
  assert.equal(placed.byNode.get("review"), undefined);
  assert.deepEqual(placed.general, [issues[1], issues[3]]);
});

test("a check is shown only for the exact draft the server checked", () => {
  const spec = draft([rule, summary, review, save]);
  const renamed = { ...spec, name: "Ticket desk 2" };
  const issues = [{ code: "x", message: "A problem.", node_id: null, field: null }];
  assert.deepEqual(ui.shownCheck(null, spec), { state: "checking" });
  assert.deepEqual(ui.shownCheck({ spec, issues }, spec), { state: "checked", issues });
  // An answer for an earlier draft is not shown for the one on screen.
  assert.deepEqual(ui.shownCheck({ spec, issues }, renamed), { state: "checking" });
  assert.deepEqual(ui.shownCheck({ spec, failed: "Offline." }, spec), {
    state: "failed",
    message: "Offline.",
  });
  assert.deepEqual(ui.shownCheck({ spec, failed: "Offline." }, renamed), { state: "checking" });
});

test("the builder is read-only while an action such as a save is in flight", () => {
  assert.equal(ui.builderEditable(true, false), true);
  assert.equal(ui.builderEditable(true, true), false);
  assert.equal(ui.builderEditable(false, false), false);
});

test("each typed panel is shown by the right it needs, independently of the others", () => {
  assert.deepEqual(ui.typedPanels({ canAuthor: true, canSubmit: true, canActivate: false, canManage: false }), {
    builder: true,
    request: true,
    release: true,
  });
  assert.deepEqual(ui.typedPanels({ canAuthor: false, canSubmit: true, canActivate: false, canManage: false }), {
    builder: false,
    request: true,
    release: false,
  });
  assert.deepEqual(ui.typedPanels({ canAuthor: false, canSubmit: false, canActivate: true, canManage: false }), {
    builder: false,
    request: false,
    release: true,
  });
  assert.deepEqual(ui.typedPanels({ canAuthor: false, canSubmit: false, canActivate: false, canManage: false }), {
    builder: false,
    request: false,
    release: false,
  });
});

test("each kind of block offers its own ways out, and a saved result none", () => {
  assert.deepEqual(ui.exitPorts(review), ["approved"]);
  assert.deepEqual(ui.exitPorts(save), []);
  assert.deepEqual(ui.exitPorts(rule), ["next"]);
  assert.deepEqual(ui.exitPorts({ kind: "condition" }), ["yes", "no"]);
  assert.equal(ui.portWords("approved"), "on approval");
});

test("an analyst connects and disconnects blocks freely; the draft is not repaired", () => {
  const full = draft([rule, summary, review, save]);
  assert.deepEqual(ui.connectionsFrom(full, "review"), [
    { source: "review", target: "publish", port: "approved" },
  ]);
  const cut = ui.disconnect(full, { source: "review", target: "publish", port: "approved" });
  assert.deepEqual(ui.connectionsFrom(cut, "review"), []);
  // The draft wired straight from the AI draft to the saved result is kept as made.
  const wrong = ui.connect(cut, "summary", "publish", "next");
  assert.deepEqual(ui.connectionsFrom(wrong, "summary"), [
    { source: "summary", target: "review", port: "next" },
    { source: "summary", target: "publish", port: "next" },
  ]);
  // The same connection twice, to itself or to a missing block, changes nothing.
  assert.equal(ui.connect(wrong, "summary", "publish", "next"), wrong);
  assert.equal(ui.connect(wrong, "summary", "summary", "next"), wrong);
  assert.equal(ui.connect(wrong, "summary", "gone", "next"), wrong);
  // What is left to connect excludes the block itself and what it already reaches that way.
  assert.deepEqual(
    ui.connectTargets(full, "summary", "next").map((item) => item.id),
    ["calculate", "publish"],
  );
});

test("removing a block takes its connections; adding it back restores the type's own", () => {
  const full = draft([rule, summary, review, save]);
  const without = ui.removeBlock(full, "review");
  assert.deepEqual(without.nodes.map((item) => item.id), ["calculate", "summary", "publish"]);
  assert.deepEqual(without.edges, [{ source: "calculate", target: "summary", port: "next" }]);
  const restored = ui.addRoleBlock(definition, without, "review");
  assert.deepEqual(new Set(restored.nodes.map((item) => item.id)), new Set(["calculate", "summary", "review", "publish"]));
  assert.deepEqual(new Set(restored.edges.map(JSON.stringify)), new Set(full.edges.map(JSON.stringify)));
  // A block already there is not added twice, and an unknown role adds nothing.
  assert.equal(ui.addRoleBlock(definition, full, "review"), null);
  assert.equal(ui.addRoleBlock(definition, full, "other"), null);
  // An optional block on a draft that fits is added as the type's accepted graph for it.
  const lean = draft([rule, review, save]);
  const withSummary = ui.addRoleBlock(definition, lean, "summary");
  assert.deepEqual(withSummary.edges, definition.variants[0].edges);
  assert.equal(withSummary.id, "ticket-desk");
});

test("a refused removal is shown on the row of the block that is missing", () => {
  const without = ui.removeBlock(draft([rule, summary, review, save]), "review");
  const issues = [
    {
      code: "type_block_missing",
      message: "This ticket review has no Review block. Every ticket review needs one. Add the Review block and connect it.",
      node_id: null,
      field: null,
    },
    { code: "type_connection", message: "'Draft' is not connected.", node_id: "summary", field: null },
    { code: "type_inputs", message: "Fields.", node_id: null, field: null },
  ];
  const placed = ui.placeRoleIssues(issues, definition, without);
  assert.deepEqual(placed.byMissingRole.get("review"), [issues[0]]);
  assert.deepEqual(placed.byNode.get("summary"), [issues[1]]);
  assert.deepEqual(placed.general, [issues[2]]);
  // With the block present, a problem naming no block stays with the workflow.
  const kept = ui.placeRoleIssues([issues[0]], definition, draft([rule, summary, review, save]));
  assert.deepEqual(kept.general, [issues[0]]);
  assert.equal(kept.byMissingRole.size, 0);
});

test("a block may read another block's output, and stop reading it; nothing is repaired", () => {
  const outputs = new Map([["model.ticket-brief.v1", ["brief"]]]);
  const full = draft([rule, summary, review, save]);
  assert.deepEqual(ui.readableOutputs(full, save, outputs), [
    { source: "summary", label: "Draft a ticket summary", field: "brief" },
  ]);
  // A block does not read its own output.
  assert.deepEqual(ui.readableOutputs(full, summary, outputs), []);
  const wired = ui.readField(full, "publish", "summary", "brief");
  const saved = wired.nodes.find((item) => item.id === "publish");
  assert.deepEqual(saved.bindings.brief, { source: "summary", field: "brief" });
  assert.deepEqual(ui.readsFromBlocks(wired, saved), [{ name: "brief", source: "summary", field: "brief" }]);
  // A name already taken gets the block's name in front.
  const twice = ui.readField(wired, "publish", "summary", "brief");
  assert.deepEqual(
    Object.keys(twice.nodes.find((item) => item.id === "publish").bindings),
    ["brief", "summary_brief"],
  );
  // Reading from a block that is not there, or from itself, changes nothing.
  assert.equal(ui.readField(full, "publish", "gone", "brief"), full);
  assert.equal(ui.readField(full, "publish", "publish", "brief"), full);
  const back = ui.stopReading(wired, "publish", "brief");
  assert.deepEqual(back.nodes.find((item) => item.id === "publish").bindings, {});
  assert.equal(ui.stopReading(full, "publish", "nothing"), full);
});
