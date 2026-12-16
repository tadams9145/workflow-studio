import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/PricingCases.tsx";
      export * from "./src/PricingRelease.tsx";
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
  // Node builtins stay real imports; bundled CommonJS reaches them through this require.
  external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);
const render = (component, props) =>
  ui.renderToStaticMarkup(ui.h(component, props));
const text = (html) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

const summary = {
  name: "Pricing change review",
  description: "Synthetic.",
  reads: ["generation (integer, required)", "dossier (object, required)"],
  ai_drafts: [
    "“Draft a request summary” writes an AI draft with “Draft service brief”.",
  ],
  rules: ["“Is an OPA in flight?” checks whether the value equals 'in_flight'"],
  decides: [
    "“Review the exact proposal”: a person with review permission approves or returns it.",
  ],
  saves: ["“Publish the approved proposal” saves route after approval."],
  access: [
    "“Draft service brief” reads description through the scripted-model connection",
  ],
  blocks: [
    {
      label: "Review the exact proposal",
      kind: "review",
      settings: ["Expires after 3600 seconds"],
    },
  ],
  connections: ["“Evaluate cited changes” then → “Review the exact proposal”"],
  digest: "a".repeat(64),
};
const result = (name, passed, extra = {}) => ({
  name,
  passed,
  action: "approve",
  expected_route: "route",
  expected_outcome: "approved",
  actual_route: "route",
  actual_outcome: passed ? "approved" : "returned",
  status: passed ? "completed" : "rejected",
  failures: passed
    ? []
    : ["Expected the request to be approved, but it was returned."],
  ...extra,
});
const run = {
  mode: "synthetic/offline",
  revision: 2,
  results: [result("above-reference", true), result("below-reference", false)],
  results_digest: "b".repeat(64),
  ran_by: "analyst",
  ran_at: "2026-12-03T14:00:00Z",
};
const state = (over = {}) => ({
  workflow_id: "finance-acr-demo-v1",
  revision: 2,
  cases: [],
  edited_by: "analyst",
  edited_at: "2026-12-03T14:00:00Z",
  run,
  confirmation: null,
  summary,
  ready: false,
  blockers: ["Every case must pass, with at least three cases."],
  ...over,
});

test("case forms read the request fields back from a stored case", () => {
  const form = ui.caseForm({
    name: "in-flight-opa",
    inputs: {
      generation: 1,
      dossier: { opa_status: "in_flight", changes: [{ requested: "105.00" }] },
    },
    action: "reject",
    expected_route: "return",
    expected_outcome: "returned",
  });
  assert.equal(form.requested, "105.00");
  assert.equal(form.opa_status, "in_flight");
  assert.ok(form.inputs);
  const base = { ...form, name: "a", requested: "120.00" };
  assert.deepEqual(
    ui.formProblems([base, { ...base, name: "b" }, { ...base, name: "c" }]),
    [],
  );
  assert.ok(
    ui.formProblems([base, base]).some((p) => p.includes("between 3 and 12")),
  );
  assert.ok(
    ui.formProblems([base, base, base]).some((p) => p.includes("own name")),
  );
  assert.ok(
    ui
      .formProblems([
        base,
        { ...base, name: "b" },
        { ...base, name: "c", requested: "12x" },
      ])
      .some((p) => p.includes("120.00")),
  );
});

test("Submit and confirmation follow the server's readiness and never run ahead of edits", () => {
  assert.equal(ui.submitAllowed(null, false), false);
  assert.equal(ui.submitAllowed(state(), false), false);
  assert.equal(
    ui.submitAllowed(state({ ready: true, blockers: [] }), false),
    true,
  );
  assert.equal(
    ui.submitAllowed(state({ ready: true, blockers: [] }), true),
    false,
  );
  // Exactly three with one failing: the server says it cannot be confirmed.
  const three = {
    ...run,
    results: [result("a", true), result("b", true), result("c", false)],
  };
  assert.equal(
    ui.confirmAllowed(state({ run: three, can_confirm: false }), false),
    false,
  );
  // Four with three passing (both outcomes) and one failing: confirmable, failure still shown.
  const four = {
    ...run,
    results: [
      result("a", true),
      result("b", true, {
        action: "reject",
        actual_outcome: "returned",
        expected_outcome: "returned",
      }),
      result("c", true),
      result("d", false),
    ],
  };
  assert.equal(
    ui.confirmAllowed(state({ run: four, can_confirm: true }), false),
    true,
  );
  assert.equal(
    ui.confirmAllowed(state({ run: four, can_confirm: true }), true),
    false,
  );
  assert.equal(
    ui.confirmAllowed(
      state({
        run: four,
        can_confirm: true,
        confirmation: { results_digest: four.results_digest },
      }),
      false,
    ),
    false,
    "already confirmed for these results",
  );
  assert.match(text(render(ui.CaseResults, { run: four })), /d .* Failed/);
});

test("results show why each failed case failed and the summary shows every section", () => {
  const html = text(render(ui.CaseResults, { run }));
  assert.match(html, /above-reference .* Passed/);
  assert.match(
    html,
    /Expected the request to be approved, but it was returned\./,
  );
  assert.match(html, /Run by analyst at 2026-12-03T14:00:00Z/);
  const words = text(render(ui.SummaryView, { summary }));
  for (const heading of [
    "What it reads",
    "What AI drafts",
    "Which rules apply",
    "Who decides",
    "What is saved",
    "Access it needs",
    "Every block and setting",
    "Expires after 3600 seconds",
    "No model wrote it",
  ])
    assert.ok(words.includes(heading), heading);
  assert.match(text(render(ui.Blockers, { items: [] })), /Ready to submit/);
});

test("the panel says cases must use made-up data", () => {
  const html = text(
    render(ui.PricingCases, {
      api: () => new Promise(() => {}),
      workflowId: "finance-acr-demo-v1",
      revision: 2,
      canAuthor: true,
      canPublish: true,
      onSubmit: async () => {},
    }),
  );
  assert.match(html, /Cases must use made-up data/);
});

const governance = (over = {}) => ({
  release_digest: "c".repeat(64),
  authors: ["analyst"],
  publisher: "analyst",
  published_at: "2026-12-03T14:05:00Z",
  status: "published",
  changed_by: null,
  changed_at: null,
  ...over,
});
const evidence = {
  release_id: "rel_" + "a".repeat(24),
  workflow_id: "finance-acr-demo-v1",
  version: 1,
  release_digest: "c".repeat(64),
  revision: 2,
  cases: [],
  run: { ...run, results: [result("above-reference", true)] },
  confirmation: {
    revision: 2,
    results_digest: run.results_digest,
    summary_digest: summary.digest,
    confirmed_by: "analyst",
    confirmed_at: "2026-12-03T14:01:00Z",
  },
  summary,
  access: [
    "Reviewers need the review permission and the pricing approval level.",
  ],
  recorded_at: "2026-12-03T14:05:00Z",
};

test("Activate shows only by permission, on a submitted release, for its own evidence", () => {
  assert.equal(
    ui.activateVisible(false, governance(), evidence),
    false,
    "analyst",
  );
  assert.equal(
    ui.activateVisible(true, governance(), evidence),
    true,
    "release owner",
  );
  assert.equal(
    ui.activateVisible(true, governance({ status: "active" }), evidence),
    false,
  );
  assert.equal(ui.activateVisible(true, governance(), null), false);
  assert.equal(
    ui.activateVisible(
      true,
      governance({ release_digest: "d".repeat(64) }),
      evidence,
    ),
    false,
    "evidence from another release",
  );
});

test("the release owner sees summary, access, case results, and who and when", () => {
  const pending = text(
    render(ui.ReleaseEvidenceView, { evidence, governance: governance() }),
  );
  assert.match(pending, /Submitted by analyst at 2026-12-03T14:05:00Z/);
  assert.match(pending, /Activated by Not yet/);
  assert.match(pending, /Reviewers need the review permission/);
  assert.match(pending, /above-reference/);
  assert.match(pending, /What AI drafts/);
  assert.match(pending, /confirmed by analyst at 2026-12-03T14:01:00Z/);
  const active = text(
    render(ui.ReleaseEvidenceView, {
      evidence,
      governance: governance({
        status: "active",
        changed_by: "release-owner",
        changed_at: "2026-12-03T14:09:00Z",
      }),
    }),
  );
  assert.match(active, /Activated by release-owner at 2026-12-03T14:09:00Z/);
  assert.match(active, /Version 1/);
  const foreign = text(
    render(ui.ReleaseEvidenceView, {
      evidence,
      governance: governance({ release_digest: "d".repeat(64) }),
    }),
  );
  assert.match(foreign, /does not belong to this exact release/);
});
