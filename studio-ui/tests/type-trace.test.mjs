// Certified drafts may use different block IDs, labels and field names from the pack.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const { outputFiles: [bundle] } = await build({
  stdin: {
    contents: `
      export * from "./src/type-builder.ts";
      export * from "./src/type-trace.ts";
      export * from "./src/TypeTrace.tsx";
      export * from "./src/PricingV2Packet.tsx";
      export * from "./src/PricingEvidence.tsx";
      export { TypeBuilder } from "./src/TypeBuilder.tsx";
      export { TypeBlockFields } from "./src/TypeBlockFields.tsx";
      export { createElement as h } from "react";
      export { renderToStaticMarkup } from "react-dom/server.node";
    `,
    resolveDir: root,
    loader: "tsx",
  },
  absWorkingDir: root,
  tsconfig: `${root}tsconfig.json`,
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  loader: { ".css": "empty" },
  define: { "process.env.NODE_ENV": '"production"' },
  logLevel: "silent",
  external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);
const render = (component, props) => ui.renderToStaticMarkup(ui.h(component, props));
const binding = (source, field, path = []) => ({ source, field, path });
const node = (id, kind, extra = {}) => ({
  id, kind, label: id, operation: kind === "operation" ? `${id}.v1` : null,
  bindings: {}, position: { x: 0, y: 0 }, ...extra,
});
const variants = [[], ["extract"], ["summarise"], ["extract", "summarise"]];
const rule = { id: "guideline", digest: "old", version: 1 };
function template(optional) {
  const nodes = [
    node("read-request", "operation", { bindings: { request_id: binding("input", "request_id") } }),
    node("read-context", "operation"),
    ...(optional.includes("extract") ? [node("extract", "operation")] : []),
    node("check", "logic", { logic: rule }),
    ...(optional.includes("summarise") ? [node("summarise", "operation", {
      bindings: { route: binding("check", "route") },
    })] : []),
    node("review", "review", { review: { expires_after_seconds: 60 } }),
    node("save", "publish", { bindings: { route: binding("check", "route") } }),
  ];
  return {
    id: "example", schema_version: 4, nodes, inputs: [], example_input: {},
    logic_definitions: { old: { ...rule, definition: { inputs: [] } } },
    edges: nodes.slice(1).map((next, i) => ({
      source: nodes[i].id, target: next.id, port: next.kind === "publish" ? "approved" : "next",
    })),
  };
}
const definition = {
  id: "pricing-review", version: 3, label: "Pricing review",
  roles: template(variants[3]).nodes.map((step) => ({
    role: step.id, node: step.id, label: step.label, kind: step.kind,
    operation: step.operation, logic_id: step.logic?.id, ai_draft: step.id === "summarise",
    required: !variants[3].includes(step.id),
  })),
  variants: variants.map(template),
};
const get = (spec, id) => spec.nodes.find((step) => step.id === id);
function draft(optional = variants[3]) {
  const spec = template(optional);
  spec.id = "desk";
  spec.certified_type = { id: definition.id, version: 3, digest: "pin" };
  const check = get(spec, "check");
  check.label = "Apply our guideline";
  check.id = "rule-7";
  check.logic = { ...rule, digest: "new", version: 2 };
  spec.logic_definitions = { new: { ...check.logic, definition: { inputs: [] } } };
  for (const edge of spec.edges) {
    if (edge.source === "check") edge.source = check.id;
    if (edge.target === "check") edge.target = check.id;
  }
  for (const step of spec.nodes) {
    if (step.bindings.route) step.bindings.route.source = check.id;
  }
  return spec;
}

test("a missing logic output is restored to the certified destination using the draft's block ID", () => {
  const spec = ui.stopReading(draft(), "save", "route");
  const slots = ui.mappingSlots(definition, spec, "save");
  assert.deepEqual(slots.map(({ name, source }) => [name, source]), [
    ["route", binding("rule-7", "route")],
  ]);
  const restored = ui.restoreMapping(definition, spec, "save", "route");
  assert.deepEqual(get(restored, "save").bindings, { route: binding("rule-7", "route") });
  assert.deepEqual(get(spec, "save").bindings, {});
  assert.equal(ui.restoreMapping(definition, spec, "save", "summary"), spec);
  const missing = ui.removeBlock(spec, "rule-7");
  assert.equal(ui.restoreMapping(definition, missing, "save", "route"), missing);
  const html = render(ui.TypeBlockFields, {
    definition, spec, node: get(spec, "save"), label: "Save", editable: true, outputs: new Map(),
  });
  assert.match(html, /Restore route/);
  assert.match(html, /Apply our guideline/);
  assert.match(html, /Source for route/);
});

test("the sales benchmark uses its alias and an exact path, never an invented output name", () => {
  const from = node("benchmark", "operation");
  const save = node("publish", "publish", {
    bindings: {
      benchmark_total_change: binding("benchmark", "published_total_change"),
      nested: binding("benchmark", "group", ["total"]),
    },
  });
  const pack = {
    roles: [
      { role: "read", node: from.id, kind: from.kind, operation: from.operation, required: true },
      { role: "save", node: save.id, kind: save.kind, required: true },
    ],
    variants: [{ nodes: [from, save] }],
  };
  const spec = { nodes: [{ ...from, id: "other" }, { ...save, bindings: {
    benchmark_total_change: binding("other", "unrelated"), keep: binding("input", "date"),
  } }] };
  const first = ui.restoreMapping(pack, spec, "publish", "benchmark_total_change");
  const restored = ui.restoreMapping(pack, first, "publish", "nested");
  assert.deepEqual(get(restored, "publish").bindings, {
    benchmark_total_change: binding("other", "published_total_change"),
    nested: binding("other", "group", ["total"]), keep: binding("input", "date"),
  });
  assert.equal(ui.restoreMapping(pack, restored, "publish", "published_total_change"), restored);
  const html = render(ui.TypeBlockFields, {
    definition: pack, spec, node: get(spec, "publish"), label: "Save", editable: false, outputs: new Map(),
  });
  assert.match(html, /benchmark_total_change/);
  assert.doesNotMatch(html, /<button|<select/);
});

test("all variant transitions retain edited settings and IDs and adapt only the affected connections", () => {
  for (const before of variants) for (const after of variants) {
    const spec = draft(before);
    get(spec, "review").review.expires_after_seconds = 600;
    get(spec, "review").bindings.note = binding("rule-7", "detail", ["text"]);
    get(spec, "review").position = { x: 12, y: 8 };
    get(spec, "save").bindings = {};
    spec.example_input = { request_id: "sample" };
    const original = structuredClone(spec);
    const next = ui.withOptional(definition, spec, after);
    assert.deepEqual(get(next, "review"), get(spec, "review"));
    assert.deepEqual(get(next, "save").bindings, {});
    assert.deepEqual(next.example_input, spec.example_input);
    assert.deepEqual(get(next, "rule-7").logic, get(spec, "rule-7").logic);
    assert.deepEqual(next.logic_definitions, spec.logic_definitions);
    assert.deepEqual(next.edges, draft(after).edges);
    if (after.includes("summarise"))
      assert.deepEqual(get(next, "summarise").bindings.route, binding("rule-7", "route"));
    assert.deepEqual(spec, original);
  }
});

test("removed blocks recover their own settings within the editor without leaking into saved drafts", () => {
  const spec = draft();
  const removed = new Map();
  get(spec, "extract").label = "Check the document";
  get(spec, "summarise").label = "Draft an explanation";
  get(spec, "summarise").bindings = {};
  const noSummary = ui.withOptional(definition, spec, ["extract"], removed);
  const neither = ui.withOptional(definition, noSummary, [], removed);
  assert.doesNotMatch(JSON.stringify(neither), /Check the document|Draft an explanation/);
  const restored = ui.withOptional(definition, neither, variants[3], removed);
  assert.deepEqual(get(restored, "extract"), get(spec, "extract"));
  assert.deepEqual(get(restored, "summarise"), get(spec, "summarise"));
  assert.equal(get(ui.withOptional(definition, neither, variants[3]), "extract").label, "extract");
  const cut = ui.disconnect(spec, spec.edges.at(-1));
  assert.ok(!ui.withOptional(definition, cut, []).edges.some((edge) => edge.target === "save"));
});

const trace = {
  workflowId: "desk", revision: 7, name: "open change", source: "case",
  steps: [
    { node_id: "read-context", status: "completed" },
    { node_id: "in-flight", status: "completed" },
    { node_id: "check", status: "completed" },
    { node_id: "review", status: "blocked" },
  ],
  observed: { route: "return-to-preparer" },
};
const builder = (spec, props = {}) => render(ui.TypeBuilder, {
  type: { definition }, spec, editable: true, busy: false, dirty: false,
  revision: 7, trace, ...props,
});

test("the fixed in-flight check is visible between context and the next step for all pricing variants only", () => {
  for (const version of [2, 3]) for (const optional of variants) {
    const spec = draft(optional);
    spec.certified_type.version = version;
    const original = structuredClone(spec);
    const html = builder(spec, { type: { definition: { ...definition, version } } });
    const next = optional.includes("extract") ? "extract" : "Apply our guideline";
    assert.ok(html.includes(`read-context goes to Change in flight? Change in flight? goes to ${next}.`));
    assert.match(html, /data-role="in-flight"/);
    assert.match(html, /Fixed check/);
    assert.doesNotMatch(html, /type-block-in-flight-name|Remove Change in flight/);
    assert.deepEqual(spec, original);
  }
  const other = builder(draft(), { type: { definition: { ...definition, id: "generic" } } });
  assert.doesNotMatch(other, /Change in flight\?/);
  const cut = ui.disconnect(draft(), draft().edges[1]);
  assert.doesNotMatch(builder(cut), /read-context goes to Change in flight/);
});

test("keyboard controls and the list share recorded statuses, including a renamed rule and blocked review", () => {
  const html = builder(draft());
  assert.match(html, /Simulated case/);
  assert.match(html, /return-to-preparer/);
  assert.match(html, /<button[^>]*aria-controls="type-row-check"[^>]*aria-pressed=/);
  assert.match(html, /data-role="check"[^>]*data-trace-status="completed"/);
  assert.match(html, /data-role="review"[^>]*data-trace-status="blocked"/);
  assert.doesNotMatch(html, /data-role="save"[^>]*data-trace-status=/);
  assert.match(html, /Apply our guideline · Completed/);
  assert.doesNotMatch(html, /Not reached|Simulated approval/);
  const comparison = builder(draft(), {
    trace: { ...trace, source: "comparison", firstDifference: "check", steps: [] },
  });
  assert.match(comparison, /data-role="check"[^>]*data-first-difference="true"/);
  assert.match(comparison, /First difference/);
  assert.doesNotMatch(comparison, /data-trace-status="completed"/);
});

test("a draft change drops trace evidence and step names never substitute for bound IDs", () => {
  for (const props of [{ dirty: true }, { revision: 8 }, { trace: { ...trace, workflowId: "other" } }]) {
    assert.doesNotMatch(builder(draft(), props), /Simulated case|return-to-preparer|data-trace-status=/);
  }
  const spec = draft();
  get(spec, "save").label = "check";
  const html = builder(spec, { trace: { ...trace, steps: [
    { node_id: "unknown", status: "completed" },
    { node_id: "rule-7", role_id: "check", status: "blocked" },
  ] } });
  assert.match(html, /data-role="check"[^>]*data-trace-status="blocked"/);
  assert.doesNotMatch(html, /data-role="save"[^>]*data-trace-status=/);
  assert.match(html, /1 recorded step could not be matched/);
});

test("rehearsal choices come from the pack and trace controls require recorded steps on this revision", () => {
  const cases = Array.from({ length: 6 }, (_, i) => ({
    name: `case-${i}`, form: { request_id: `sample-${i}` },
  }));
  const choices = ui.rehearsalChoices({ definition, cases });
  assert.deepEqual(choices.map((choice) => choice.value), cases.map((item) => item.form.request_id));
  assert.deepEqual(ui.rehearsalChoices({ definition: { ...definition, version: 1 }, cases }), []);
  const run = { revision: 7, results: [trace, { name: "historical" }] };
  const html = render(ui.TraceCaseButtons, { workflowId: "desk", revision: 7, run });
  assert.match(html, /Trace open change/);
  assert.match(html, /historical · No steps recorded/);
  assert.doesNotMatch(html, /Trace historical/);
  assert.equal(render(ui.TraceCaseButtons, { workflowId: "desk", revision: 8, run }), "");
});

const packet = {
  type: { id: "pricing-review", version: 3 },
  run: { id: "run-1", status: "in_review" },
  request: { request_id: "sample", resubmission: 0, agreement_id: "synthetic-agreement" },
  freshness: { state: "current", changes: [] }, digest: "d".repeat(64),
  decision_eligibility: "eligible",
  route: { id: "return-to-preparer", label: "Return to the preparer" },
  approval_level: "standard", outcome: "insufficient",
  findings: [
    { id: "price.below-floor", rule_version: "guideline@7/price.below-floor",
      class: "source", route: "senior-review", lines: ["A"], label: "Below floor" },
    { id: "document.price-differs", rule_version: "guideline@7/document.price-differs",
      class: "ai-assisted", route: "return-to-preparer", lines: ["B"], label: "Document discrepancy" },
  ],
  attachments: [{ attachment_id: "file", name: "example.txt" }],
  comparison: [
    { line_id: "A", item: "Repeated", source: { requested_price: "1.00", currency: "USD",
      current_price: "5.00", floor_price: "3.00" }, extracted: [], status: "not-verified" },
    { line_id: "B", item: "Repeated", source: { requested_price: "2.00", currency: "CAD",
      current_price: null, floor_price: null }, status: "differs",
      extracted: [{ price: "4.00", currency: "CAD", where: { attachment_id: "file", line: 5 } }] },
  ],
  draft: { label: "AI draft", sentences: [{ text: "synthetic model text", finding: "price.below-floor" }] },
  evidence: { synthetic: true }, checks: [],
};

test("the strictest route leads and links only its own lines to currency and document evidence", () => {
  const original = structuredClone(packet);
  const html = render(ui.PricingEvidence, { packet });
  assert.ok(html.indexOf("Document discrepancy") < html.indexOf("Below floor"));
  assert.match(html, /Strictest finding/);
  assert.match(html, /guideline@7\/document.price-differs/);
  assert.match(html, /AI-assisted/);
  assert.match(html, /Senior review/);
  assert.match(html, /2.00 CAD/);
  assert.match(html, /3.00 USD/);
  assert.match(html, /4.00 CAD/);
  assert.match(html, /example.txt, line 5/);
  assert.match(html, /AI-proposed/);
  const controls = [...html.matchAll(/aria-controls="([^"]+)"/g)].map(([, id]) => id);
  assert.equal(controls.length, 2);
  const first = html.match(new RegExp(`<tr id="${controls[0]}"[^>]*>(.*?)</tr>`))?.[1];
  assert.match(first, /Line B/);
  assert.doesNotMatch(first, /Line A|1.00 USD/);
  assert.deepEqual(packet, original);
});

test("missing line evidence, source fields and AI proposals remain explicitly unavailable", () => {
  const html = render(ui.PricingEvidence, { packet: {
    ...packet, comparison: packet.comparison.slice(0, 1),
    findings: [packet.findings[1], { id: "missing", label: "Request check", class: "source",
      lines: [], route: "senior-review", rule_version: "missing@1" }],
  } });
  assert.match(html, /Line B · Evidence unavailable/);
  assert.match(html, /Source field not recorded/);
  assert.match(html, /Not verified/);
  assert.doesNotMatch(html, /aria-controls=|example.txt|Passed/);
});

test("approval explains exactly the six result fields and keeps review content outside them", () => {
  const html = render(ui.PricingEvidence, { packet });
  assert.match(html, /What I can see/);
  const saved = html.split("What approval will save")[1].split("</section>")[0];
  const fields = [...saved.matchAll(/<dt>([^<]+)<\/dt>/g)].map(([, name]) => name);
  assert.deepEqual(fields.sort(), ["approval_level", "findings", "packet_digest", "request_id", "resubmission", "route"]);
  assert.match(saved, /rule_version/);
  assert.match(saved, /AI-assisted/);
  assert.match(saved, /return-to-preparer/);
  assert.doesNotMatch(saved, /synthetic-agreement|Repeated|CAD|synthetic model text|Below floor|insufficient/);
  assert.match(html, /Returning the request saves no approved result/);
  const returned = render(ui.PricingEvidence, { packet: { ...packet,
    run: { ...packet.run, status: "returned" } } });
  assert.doesNotMatch(returned, /What approval will save/);
  assert.match(returned, /No approved result/);
});

test("a replacement must match the run, request, resubmission and type version before a fresh decision", () => {
  assert.equal(ui.packetMatches(packet, "run-1", packet), true);
  for (const changed of [
    { run: { id: "other" } }, { type: { id: "pricing-review", version: 2 } },
    { request: { ...packet.request, request_id: "other" } },
    { request: { ...packet.request, resubmission: 1 } },
    { digest: "" },
  ]) assert.equal(ui.packetMatches({ ...packet, ...changed }, "run-1", packet), false);
  const current = { ...packet, digest: "b".repeat(64) };
  assert.equal(ui.packetMatches(current, "run-1", packet), true);
  assert.equal(ui.decisionCurrent(current), true);
  for (const state of ["reading_again", "stale", "closed", "unknown"])
    assert.equal(ui.decisionCurrent({ ...current, freshness: { state } }), false);
  assert.equal(ui.decisionCurrent({ ...current, version_refusal: { code: "inactive" } }), false);
  assert.equal(ui.decisionCurrent({ ...current, run: { status: "returned" } }), false);
});

test("rehearsals list the six supported IDs without changing a previously unrecorded value", () => {
  const type = { definition, cases: Array.from({ length: 6 }, (_, i) => ({
    name: `case-${i}`, form: { request_id: `sample-${i}` },
  })) };
  const html = render(ui.RehearsalRequest, { type, id: "case-1", value: "other" });
  assert.match(html, /<select[^>]*id="case-1"/);
  assert.match(html, /<option value="other"[^>]*selected/);
  assert.match(html, /Not recorded/);
  assert.equal([...html.matchAll(/<option value="sample-/g)].length, 6);
});

test("restoring a missing block reconnects the selected variant to renamed source and target IDs", () => {
  const spec = draft([]);
  get(spec, "save").id = "issue";
  spec.edges.at(-1).target = "issue";
  const restored = ui.addRoleBlock(definition, ui.removeBlock(spec, "review"), "review");
  assert.deepEqual(restored.edges, spec.edges);
  assert.equal(ui.addRoleBlock(definition, spec, "check"), null);
  const save = ui.addRoleBlock(definition, ui.removeBlock(spec, "issue"), "save");
  assert.equal(get(save, "save").bindings.route.source, "rule-7");
});

test("a stale packet cannot promise an approved projection or report a missing proposal as a match", () => {
  const html = render(ui.PricingEvidence, { packet: {
    ...packet, freshness: { state: "stale" },
    comparison: [{ ...packet.comparison[0], status: "matches" }],
  } });
  assert.doesNotMatch(html, /What approval will save|Matches the request/);
  assert.match(html, /Not verified/);
});

test("ambiguous line IDs get no link and recorded source fields stay attached to the relevant rule", () => {
  const html = render(ui.PricingEvidence, { packet: {
    ...packet, comparison: [...packet.comparison, packet.comparison[0]],
    findings: [{ ...packet.findings[0], source_fields: ["requested_price", "floor_price"] }],
  } });
  assert.match(html, /Line A · Evidence unavailable/);
  assert.doesNotMatch(html, /aria-controls=/);
  assert.match(html, /requested_price, floor_price/);
});

test("highlighting a rule explains its pin and the recorded status without inventing an execution", () => {
  const spec = draft();
  const html = builder(spec, { trace: {
    ...trace, source: "comparison", firstDifference: "check", steps: [],
  } });
  assert.match(html, /Role · check/);
  assert.match(html, /Rule version 2/);
  assert.match(html, /No step status recorded/);
  assert.doesNotMatch(html, /Simulated review · approved/);
});

test("removing and restoring a logic block carries exactly the required frozen definitions", () => {
  const spec = draft();
  const missing = ui.removeBlock(spec, "rule-7");
  assert.deepEqual(missing.logic_definitions, {});
  assert.deepEqual(Object.keys(spec.logic_definitions), ["new"]);
  const rebuilt = ui.addRoleBlock(definition, missing, "check");
  assert.deepEqual(Object.keys(rebuilt.logic_definitions), ["old"]);
  assert.deepEqual(get(rebuilt, "check").logic, rule);
});

test("case marks use the actual node IDs on generic drafts and never guess a role from a label", () => {
  const spec = draft();
  const { rows } = ui.displayedSteps({ ...definition, id: "other" }, spec);
  const { unmatched, byRole } = ui.traceMarks(rows, false, {
    ...trace, steps: [
      { node_id: "check", status: "completed" },
      { node_id: "rule-7", status: "blocked" },
    ],
  });
  assert.equal(unmatched, 1);
  assert.equal(byRole.get("check").status, "blocked");
});
