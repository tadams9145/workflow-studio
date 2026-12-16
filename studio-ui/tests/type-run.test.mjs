// What a typed workflow's run details show: its saved result and its AI draft, labelled.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/type-run.ts";
      export * from "./src/PricingRunDetails.tsx";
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

const pin = { id: "ticket-review", version: 1, digest: "a".repeat(64) };

test("only a release of a pinned workflow other than the pricing review is typed", () => {
  assert.equal(ui.typedRelease({ id: "ticket-desk", certified_type: pin }), true);
  assert.equal(ui.typedRelease({ id: "ticket-desk" }), false);
  assert.equal(ui.typedRelease({ id: "finance-acr-demo-v1", certified_type: pin }), false);
  assert.equal(ui.typedRelease(undefined), false);
});

test("the saved result is listed field by field, and nothing is listed before it is saved", () => {
  const run = {
    status: "completed",
    result: {
      fields: { queue: "urgent", remaining_minutes: 0, detail: { tier: "gold" } },
      origins: {},
      receipt_id: "rcp_1",
      review: "approved",
    },
  };
  assert.deepEqual(ui.savedFields(run), [
    { name: "queue", value: "urgent" },
    { name: "remaining_minutes", value: "0" },
    { name: "detail", value: '{"tier":"gold"}' },
  ]);
  assert.deepEqual(ui.savedFields({ status: "rejected", result: null }), []);
  assert.deepEqual(ui.savedFields({ status: "awaiting_review" }), []);
});

test("the AI draft is named after the type's AI draft block", () => {
  const type = {
    definition: {
      label: "Ticket review",
      roles: [
        { role: "rule", label: "Queue rule", ai_draft: false },
        { role: "summary", label: "AI summary", ai_draft: true },
      ],
    },
  };
  assert.equal(ui.draftLabel(type), "AI summary (draft)");
  assert.equal(ui.draftLabel(undefined), "AI draft");
  assert.equal(ui.historyTitle(type), "Ticket review step history");
  assert.equal(ui.historyTitle(undefined), "Certified workflow step history");
});

test("the pricing run details render as before when no type is given", () => {
  const run = {
    id: "run_1",
    release_id: "rel_1",
    release_digest: "d".repeat(64),
    workflow_name: "Pricing change review",
    version: 1,
    status: "awaiting_review",
    inputs: {},
    steps: [],
    receipts: {},
    approval: null,
    result: null,
    reason: null,
    created_at: "2026-12-04T17:50:00Z",
    finished_at: null,
  };
  const html = ui.renderToStaticMarkup(ui.h(ui.PricingRunDetails, { api: async () => ({}), run }));
  assert.match(html, /Pricing step history/);
  assert.doesNotMatch(html, /Saved result/);
});

test("a run's kind is decided before any run details are drawn", () => {
  const pricingRun = { release_id: "rel_p", inputs: { dossier: {} } };
  const other = { release_id: "rel_t", inputs: { age_minutes: 12 } };
  // A run with a dossier waits until its release is known to be, or not to be, the pricing review's.
  assert.equal(ui.historyKind(pricingRun, undefined, undefined), "unknown");
  assert.equal(ui.historyKind(pricingRun, "rel_other", undefined), "unknown");
  assert.equal(ui.historyKind(pricingRun, "rel_p", "rel_p"), "pricing");
  assert.equal(ui.historyKind(pricingRun, "rel_p", undefined), "other");
  // A run without one is never the pricing review's.
  assert.equal(ui.historyKind(other, undefined, undefined), "other");
});

test("the AI draft in run details is described truthfully for whoever reads it", () => {
  assert.equal(
    ui.DRAFT_NOTE,
    "Written by AI and shown for the review. It was left out of the saved result.",
  );
});

test("a typed run's details are shown when its version is no longer active", () => {
  const pin = { id: "ticket-review", version: 1, digest: "a".repeat(64) };
  assert.equal(ui.typedDetails({ id: "ticket-desk", certified_type: pin }, false), "frozen");
  // The contract is refused for an inactive version, but its stored evidence says it is typed.
  assert.equal(ui.typedDetails(undefined, true), "retained");
  assert.equal(ui.typedDetails(undefined, false), "none");
  assert.equal(ui.typedDetails({ id: "plain" }, false), "none");
  assert.equal(
    ui.INACTIVE_NOTE,
    "This version is no longer active, so block names from its definition are not shown.",
  );
});

test("the request a run kept is listed field by field", () => {
  assert.deepEqual(ui.requestFields({ inputs: { age_minutes: 12, severity: "critical", tags: ["a"] } }), [
    { name: "age_minutes", value: "12" },
    { name: "severity", value: "critical" },
    { name: "tags", value: '["a"]' },
  ]);
  assert.deepEqual(ui.requestFields({ inputs: {} }), []);
});

test("a rule step's history shows what the rule recommended, named as the type names it", () => {
  const observed = [{ name: "route", label: "Recommended route", path: ["route"] }];
  const rule = { logic: { pin: {} }, payload: { route: "enhanced", score: 3 } };
  assert.deepEqual(ui.stepRecommendation(rule, observed), [
    { name: "route", label: "Recommended route", value: "enhanced" },
    { name: "score", label: "score", value: "3" },
  ]);
  // A step that is not a rule's, or a receipt that was not read, shows nothing.
  assert.deepEqual(ui.stepRecommendation({ payload: { route: "standard" } }, observed), []);
  assert.deepEqual(ui.stepRecommendation(undefined, observed), []);
  assert.deepEqual(ui.stepRecommendation({ logic: {}, payload: { route: null } }), [
    { name: "route", label: "route", value: "None" },
  ]);
});

test("a rule step whose receipt is not read shows the route the run's step record names", () => {
  const observed = [{ name: "route", label: "Recommended route", path: ["route"] }];
  assert.deepEqual(ui.stepRecommendation(undefined, observed, "enhanced_review"), [
    { name: "route", label: "Recommended route", value: "enhanced_review" },
  ]);
  // The receipt, where it is read, is what is shown.
  assert.deepEqual(
    ui.stepRecommendation({ logic: {}, payload: { route: "standard_review" } }, observed, "x"),
    [{ name: "route", label: "Recommended route", value: "standard_review" }],
  );
  assert.deepEqual(ui.stepRecommendation(undefined, observed, ""), []);
});
