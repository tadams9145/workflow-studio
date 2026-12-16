import assert from "node:assert/strict";
import { test } from "node:test";
import { build, stop } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
async function loadComponents() {
  try {
    const {
      outputFiles: [bundle],
    } = await build({
      stdin: {
        contents: `
          export * from "./src/VersionChanges.tsx";
          export * from "./src/case-run.ts";
          export { TypeBuilder } from "./src/TypeBuilder.tsx";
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
      external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
      banner: {
        js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
      },
    });
    return await import(
      `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
    );
  } finally {
    stop();
  }
}
const ui = await loadComponents();
function render(component, props) {
  assert.equal(typeof component, "function");
  return ui.renderToStaticMarkup(ui.h(component, props));
}
const words = (html) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
const submitted = {
  expected: { route: "senior-review" },
  action: "approve",
  expected_outcome: "approved",
};
const revised = { ...submitted, expected: { route: "return-to-preparer" } };
const active = {
  source_digest: "1".repeat(64),
  steps: ["check", "review", "save"].map((node_id) => ({
    node_id,
    status: "completed",
  })),
  observed: submitted.expected,
  outcome: "approved",
  business: { route: "senior-review" },
  origins: { route: "check.route" },
  metadata: { packet_digest: "a".repeat(64) },
  findings: [],
  approval_level: "senior",
  passed_submitted: true,
  passed_draft: false,
};
const draft = {
  ...active,
  observed: revised.expected,
  passed_submitted: false,
  passed_draft: true,
  business: { route: "return-to-preparer" },
  findings: [
    {
      id: "minimum",
      rule_version: "prices@2/minimum",
      class: "source",
      label: "Below the minimum",
      lines: ["L1"],
      route: "return-to-preparer",
    },
  ],
};
const definition = {
  type_id: "pricing-review",
  type_version: 3,
  reviewers: { review: { permission: "review", evidence_max_age_seconds: 60 } },
  origins: { "save.route": "check.route" },
  schema: { save: { route: { type: "string" } } },
  rules: {
    minimum: {
      left: "requested_price",
      operator: "lt",
      right: "100.00",
      route: "return-to-preparer",
    },
  },
  caller_issues: [],
};
const changed = {
  name: "below-minimum",
  action: "approve",
  membership: "matched",
  comparable: true,
  submitted_expectation: submitted,
  draft_expectation: revised,
  expectation_changed: true,
  active,
  draft,
  facts: { request: { open_changes: 0 }, L1: { requested_price: "87.00" } },
  changes: ["route", "findings", "business"],
  first_difference: "check",
  metadata_changes: ["packet_digest"],
};
const missing = {
  name: "was-here",
  membership: "missing",
  comparable: false,
  submitted_expectation: submitted,
  changes: [],
  metadata_changes: [],
  reason: "Missing from the draft.",
};
const report = {
  mode: "synthetic/offline",
  workflow_id: "prices",
  revision: 7,
  active_release_id: "rel_123",
  active_digest: "a".repeat(64),
  active_version: 4,
  draft_digest: "b".repeat(64),
  reviewer_changed: false,
  schema_changed: true,
  origins_changed: false,
  active: definition,
  draft: definition,
  compatibility: {
    status: "breaking",
    changes: [
      {
        kind: "breaking",
        code: "field_removed",
        path: "/published/save/fields/old",
        remediation: "Update the caller.",
      },
    ],
  },
  cases: [
    changed,
    {
      ...changed,
      membership: "added",
      name: "new-case",
      submitted_expectation: null,
    },
    {
      ...missing,
      membership: "input_changed",
      name: "unknown",
      action: "approve",
      draft_expectation: submitted,
      reason: "No recorded request.",
    },
    missing,
  ],
};

test("the optional action is explicitly synthetic and does not load or qualify on render", () => {
  const html = render(ui.CompareWithActive, {
    workflowId: "prices",
    revision: 7,
    cases: [],
    disabled: true,
    bind: () => {
      throw new Error("Automatic rehearsal");
    },
  });
  assert.match(html, /<button[^>]*disabled[^>]*>[^]*Compare with active/);
  assert.match(words(html), /synthetic/i);
  assert.match(words(html), /submission/i);
});

test("a selected change explains the route, old failure and separate metadata", () => {
  const html = render(ui.ComparisonReport, {
    report,
    selected: changed.name,
    onSelect: () => {},
  });
  const text = words(html);
  for (const item of [
    /version 4/i,
    /revision 7/i,
    /First differing step/i,
    /Below the minimum/,
    /Source request · open changes = 0/i,
    /requested price is less than 100.00/i,
    /87.00/,
    /100.00/,
    /senior.review/i,
    /return.to.preparer/i,
    /approve/i,
    /submitted expectations/i,
    /draft expectations/i,
    /failed/i,
    /passed/i,
    /packet_digest/,
    /business/i,
    /\/published\/save\/fields\/old/,
    /Update the caller/,
    /reviewer/i,
    /check.route/,
    /added/i,
    /missing/i,
    /not comparable/i,
    /No recorded request/,
  ])
    assert.match(text, item);
  assert.match(html, /<button[^>]*aria-pressed="true"/);
  assert.match(html, /aria-current="step"/);
});

test("a rule's literal threshold keeps its sign and exact precision", () => {
  const rules = { minimum: { ...definition.rules.minimum, right: "-1.05" } };
  const text = words(
    render(ui.ComparisonReport, {
      report: { ...report, draft: { ...definition, rules } },
      selected: changed.name,
      onSelect: () => {},
    }),
  );
  assert.match(text, /requested price is less than -1\.05/);
});

test("an identical business result and revised expectation do not imply a rule change", () => {
  const item = {
    ...changed,
    active,
    draft: active,
    changes: [],
    first_difference: null,
  };
  const text = words(
    render(ui.ComparisonReport, {
      report: { ...report, cases: [item] },
      selected: item.name,
      onSelect: () => {},
    }),
  );
  assert.match(text, /No behavior change/i);
  assert.match(text, /expectations changed/i);
  assert.doesNotMatch(text, /First differing step/i);
});

test("comparison refuses a delayed response for another draft or case selection", async () => {
  assert.equal(typeof ui.readComparison, "function");
  const cases = report.cases.slice(0, 3).map(({ name, draft_expectation }) => ({
    name,
    ...draft_expectation,
  }));
  for (const bad of [
    { revision: 6 },
    { workflow_id: "other" },
    { cases: [changed] },
    { cases: [{ ...changed, action: "reject" }, ...report.cases.slice(1)] },
    {
      cases: [
        { ...changed, draft_expectation: submitted },
        ...report.cases.slice(1),
      ],
    },
  ]) {
    await assert.rejects(
      ui.readComparison(async () => ({ ...report, ...bad }), "prices", {
        revision: 7,
        cases,
      }),
    );
  }
  const seen = [];
  const received = await ui.readComparison(
    async (...args) => {
      seen.push(args);
      return report;
    },
    "prices",
    { revision: 7, cases },
  );
  assert.equal(received, report);
  assert.deepEqual(seen, [
    ["/workflows/prices/cases/compare", "POST", { revision: 7, cases }],
  ]);
});

test("replays keep legacy totals separate and expose actual per-event results", () => {
  const totals = {
    ran_at: "2026-12-01",
    ran_by: "release-owner",
    total: 3,
    passed: 3,
  };
  const receipt = {
    ...totals,
    sequence: 1,
    results: [
      {
        name: "returned",
        actual_outcome: "returned",
        expected_outcome: "returned",
        observed: { route: "manual" },
        expected: { route: "manual" },
        action: "reject",
        passed: true,
        steps: [{ node_id: "review", status: "completed" }],
      },
    ],
  };
  const html = render(ui.ReplayDetails, {
    history: { legacy_totals: totals, receipts: [receipt] },
  });
  assert.match(words(html), /totals only/i);
  assert.match(words(html), /returned/i);
  assert.match(words(html), /manual/i);
  assert.equal((words(html).match(/Replay 1\b/g) ?? []).length, 1);
});

test("the builder highlights the first changed role after a block ID rename", () => {
  const spec = {
    name: "Sample",
    description: "",
    inputs: [],
    nodes: [
      {
        id: "renamed-check",
        kind: "condition",
        label: "Check",
        bindings: {},
        position: { x: 0, y: 0 },
        operation: null,
      },
      {
        id: "decide",
        kind: "review",
        label: "Review",
        bindings: {},
        position: { x: 320, y: 0 },
        operation: null,
      },
    ],
    edges: [{ source: "renamed-check", port: "yes", target: "decide" }],
  };
  const definition = {
    id: "sample",
    label: "Sample",
    variants: [spec],
    roles: spec.nodes.map((node, i) => ({
      role: i === 0 ? "check" : "review",
      node: node.id,
      label: node.label,
      kind: node.kind,
      required: true,
      operation: null,
      logic_id: null,
      detail: "Synthetic review",
    })),
  };
  const html = render(ui.TypeBuilder, {
    type: { definition },
    spec,
    highlightedRole: "check",
    api: async () => ({}),
    editable: false,
    dirty: false,
    busy: false,
  });
  assert.match(html, /data-role="check"[^>]*aria-current="step"/);
  assert.match(words(html), /First differing step/);
  assert.doesNotMatch(html, /data-role="review"[^>]*aria-current/);
  const withoutSummary = render(ui.TypeBuilder, {
    type: {
      definition: {
        ...definition,
        roles: [
          ...definition.roles,
          {
            role: "summarise",
            node: "summary",
            kind: "operation",
            operation: "summarise",
            label: "Summary",
            required: false,
            detail: "Optional draft",
          },
        ],
      },
    },
    spec,
    highlightedRole: "summarise",
    api: async () => ({}),
    editable: false,
    dirty: false,
    busy: false,
  });
  assert.match(withoutSummary, /data-role="summarise"[^>]*aria-current="step"/);
  assert.match(
    withoutSummary,
    /<figcaption[^>]*>[^]*Summary is absent from this draft\./,
  );
});

test("a release can only display replays bound to its own ID and digest", async () => {
  const identity = { release_id: "rel_1", release_digest: "a".repeat(64) };
  const receipt = { ...identity, total: 1, results: [{}], sequence: 2 };
  const page = {
    ...identity,
    receipts: [receipt],
    legacy_totals: null,
    next_before: 2,
  };
  for (const invalid of [
    { release_id: "other" },
    { legacy_totals: { ...identity, release_digest: "b".repeat(64) } },
    { receipts: [{ ...receipt, release_id: "other" }] },
    { receipts: [{ ...receipt, total: 3 }] },
  ]) {
    await assert.rejects(
      ui.readReplays(
        async () => ({ ...page, ...invalid }),
        "rel_1",
        identity.release_digest,
      ),
    );
  }
  const seen = [];
  assert.equal(
    await ui.readReplays(
      async (path) => {
        seen.push(path);
        return page;
      },
      "rel_1",
      identity.release_digest,
      3,
    ),
    page,
  );
  assert.deepEqual(seen, ["/releases/rel_1/activation-replays?before=3"]);
});

test("a caller warning cannot hide a breaking change or confuse the release it affects", () => {
  const affected = {
    ...report,
    active: { ...definition, caller_issues: ["save.route is missing."] },
  };
  const text = words(
    render(ui.ComparisonReport, {
      report: affected,
      selected: changed.name,
      onSelect: () => {},
    }),
  );
  assert.match(text, /Caller compatibility · breaking/i);
  assert.match(text, /Active version 4 · save.route is missing/);
  assert.doesNotMatch(text, /Draft revision 7 · save.route is missing/);
});

test("the comparison deadline covers both case sets and points back to comparison", () => {
  const path = "/workflows/supplier/cases/compare";
  const run = ui.requestDeadline("/workflows/supplier/cases/test", "POST");
  assert.ok(ui.requestDeadline(path, "POST") >= 2 * run);
  assert.match(ui.requestTimeoutMessage(path, "POST"), /compare with active/i);
  assert.doesNotMatch(ui.requestTimeoutMessage(path, "POST"), /run history/i);
  assert.equal(ui.requestDeadline(path, "GET"), 15_000);
  assert.equal(
    ui.requestDeadline("/workflows/a/cases/compare/extra", "POST"),
    15_000,
  );
  assert.match(
    ui.requestTimeoutMessage("/submissions", "POST"),
    /run history/i,
  );
});

test("a blocked draft still shows both runs and the refusal at the differing step", () => {
  const item = {
    ...changed,
    comparable: false,
    reason: "Draft refused the review.",
    changes: ["steps", "decision", "refusal"],
    first_difference: "review",
    draft: {
      ...draft,
      steps: [
        { node_id: "check", status: "completed" },
        { node_id: "review", status: "blocked" },
      ],
      outcome: null,
      blocked: "review_refused",
      business: null,
      passed_draft: false,
    },
  };
  const html = render(ui.ComparisonReport, {
    report: { ...report, cases: [item] },
    selected: item.name,
    onSelect: () => {},
  });
  const text = words(html);
  assert.match(html, /aria-label="Active steps"/);
  assert.match(html, /aria-label="Draft steps"/);
  assert.match(text, /Not comparable/i);
  assert.match(text, /review \(blocked\)/i);
  assert.match(text, /review_refused/);
  assert.match(text, /Simulated decision · approved/i);
  assert.match(text, /First differing step · review/i);
  assert.doesNotMatch(text, /No behavior change/i);
});

test("a refused review shows shared source facts only for matching verified reads", () => {
  const digest = "1".repeat(64);
  for (const side of ["active", "draft"]) {
    for (const other of [digest, "2".repeat(64), null, undefined]) {
      const row = {
        ...changed,
        comparable: false,
        reason: "reviewer_not_independent",
        changes: ["steps", "decision", "refusal"],
        first_difference: "review",
        [side]: {
          ...changed[side],
          source_digest: digest,
          blocked: "reviewer_not_independent",
          outcome: null,
          business: null,
        },
        [side === "active" ? "draft" : "active"]: {
          ...active,
          source_digest: other,
        },
      };
      const text = words(
        render(ui.ComparisonReport, {
          report: { ...report, cases: [row] },
          selected: row.name,
          onSelect: () => {},
        }),
      );
      assert.match(text, /Not comparable/i);
      assert.match(text, /reviewer_not_independent/);
      assert.doesNotMatch(text, /Metadata differences/i);
      if (other === digest) {
        assert.match(text, /Source request · open changes = 0/i);
        assert.match(text, /Source line L1 · requested price = 87\.00/i);
      } else {
        assert.doesNotMatch(text, /Source request|Source line L1|87\.00/i);
      }
    }
  }
});
