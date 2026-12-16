import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/frozen-submission.ts";
      export * from "./src/PricingRelease.tsx";
      export * from "./src/VersionChanges.tsx";
      export { versionReadback } from "./src/views/ReleasesView.tsx";
      export { sha256 } from "../packages/workflow-studio-client/src/canonical.ts";
      export { createElement as h } from "react";
      export { renderToStaticMarkup as render } from "react-dom/server.node";
    `,
    resolveDir: root,
    loader: "tsx",
  },
  absWorkingDir: root,
  tsconfig: root + "tsconfig.json",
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
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const digest = "b".repeat(64);
const when = "2026-12-11T00:00:00Z";
const active = {
  id: "rel_" + "a".repeat(24),
  version: 1,
  workflow_id: "sales",
  digest,
  status: "active",
};
const selected = {
  ...active,
  id: "rel_" + "b".repeat(24),
  version: 2,
  status: "published",
};
function record(target, extra = {}) {
  return {
    release_id: target.id,
    release_digest: target.digest,
    version: target.version,
    workflow_id: target.workflow_id,
    status: target.status,
    publisher: "analyst",
    authors: ["analyst"],
    published_at: when,
    submission_policy: "required",
    activation_cases: null,
    activatable: target.status === "published",
    current: active,
    ...extra,
  };
}

async function evidence(target) {
  const cases = ["approve", "reject", "approve"].map((action, index) => ({
    name: "entry-" + index,
    action,
    expected: { queue: "review" },
    expected_outcome: action === "approve" ? "approved" : "returned",
  }));
  const results = cases.map((row) => ({
    ...row,
    status: row.action === "approve" ? "completed" : "rejected",
    passed: true,
    failures: [],
    observed: row.expected,
    actual_outcome: row.expected_outcome,
    steps: [{ node_id: "review", status: "done" }],
  }));
  const summary = {
    name: "Sales",
    description: "Test",
    reads: [],
    ai_drafts: [],
    rules: [],
    decides: [],
    access: [],
    saves: [],
    connections: [],
    blocks: [{ label: "Review", kind: "review", settings: [] }],
  };
  const summary_digest = await ui.sha256(summary);
  const material = {
    revision: 1,
    spec_digest: digest,
    operations_digest: digest,
    cases_digest: await ui.sha256(cases),
    results,
  };
  const results_digest = await ui.sha256(material);
  const checked = await ui.checkedEvidence(target, {
    release_id: target.id,
    release_digest: target.digest,
    version: target.version,
    workflow_id: target.workflow_id,
    revision: 1,
    cases,
    access: [],
    recorded_at: when,
    run: {
      ...material,
      results_digest,
      mode: "synthetic/offline",
      ran_by: "tester",
      ran_at: when,
    },
    confirmation: {
      revision: 1,
      results_digest,
      summary_digest,
      confirmed_by: "person-" + target.version,
      confirmed_at: when,
    },
    summary: { ...summary, digest: summary_digest },
  });
  assert.ok(checked);
  return checked;
}

test("governance must identify the version, even when another digest is identical", async () => {
  const info = record(selected);
  const proof = await evidence(selected);
  assert.equal(ui.canActivateSubmission(true, selected, info, proof), true);
  for (const other of [
    { release_id: active.id },
    { version: active.version },
    { workflow_id: "service" },
    { release_id: undefined },
    { current: { ...active, workflow_id: "other" } },
    { current: { ...active, version: selected.version } },
    { current: { ...active, id: selected.id } },
    { submission_policy: undefined },
    { activatable: false },
  ])
    assert.equal(
      ui.canActivateSubmission(true, selected, { ...info, ...other }, proof),
      false,
      JSON.stringify(other),
    );
  assert.equal(ui.matchesGovernance(selected, record(active)), false);
  const wrong = record(active, {
    status: "published",
    publisher: "other-submitter",
  });
  const html = ui.render(
    ui.h(ui.FrozenSubmissionPanel, {
      target: selected,
      governance: wrong,
      evidence: proof,
    }),
  );
  assert.match(html, /role="alert"/);
  assert.doesNotMatch(html, /other-submitter|person-2|Sales/);
  assert.equal(ui.activateVisible(true, wrong, proof), false);
  for (const state of [null, "failed", "absent", "refused", "mismatch"])
    assert.equal(ui.canActivateVersion(true, selected, info, state), false);
});

test("an active URL answering with the candidate's valid evidence cannot claim no change", async () => {
  const before = await evidence(active);
  const after = await evidence(selected);
  assert.equal(ui.canCompareSubmissions(active, selected, before, after), true);
  assert.equal(ui.canCompareSubmissions(active, selected, after, after), false);
  assert.equal(
    ui.canCompareSubmissions(active, selected, before, before),
    false,
  );
  assert.equal(ui.canCompareSubmissions(active, active, before, before), false);
  assert.equal(
    ui.canCompareSubmissions(
      { ...active, version: 4 },
      selected,
      before,
      after,
    ),
    false,
  );
});

test("only the server-confirmed development exception permits absent evidence", () => {
  const info = record(selected, { submission_policy: "untyped-development" });
  const can = (override, state = "absent") =>
    ui.canActivateVersion(true, selected, { ...info, ...override }, state);
  assert.equal(can({}), true);
  for (const submission_policy of [
    "untyped-production",
    "required",
    "",
    null,
    undefined,
  ])
    assert.equal(can({ submission_policy }), false);
  for (const state of [null, "refused", "failed", "mismatch", {}])
    assert.equal(can({}, state), false);
  assert.equal(ui.canActivateVersion(false, selected, info, "absent"), false);
  assert.equal(ui.canActivateSubmission(true, selected, info, "absent"), false);
  assert.equal(can({ activatable: false }), false);
  assert.equal(can({ version: 1 }), false);
  const pricing = { ...selected, workflow_id: "finance-acr-demo-v1" };
  assert.equal(
    ui.canActivateVersion(
      true,
      pricing,
      record(pricing, {
        submission_policy: "untyped-development",
        current: null,
      }),
      "absent",
    ),
    false,
  );
  const html = ui.render(
    ui.h(ui.FrozenSubmissionPanel, {
      target: selected,
      governance: info,
      evidence: "absent",
    }),
  );
  assert.match(html, /development/i);
  assert.doesNotMatch(html, /Loading case evidence/);
  assert.equal(
    ui.evidenceFailure(
      { statusCode: 404, code: "type_evidence_unavailable" },
      false,
    ),
    "absent",
  );
  for (const failure of [
    { statusCode: 404 },
    { statusCode: 403, code: "type_evidence_unavailable" },
    { statusCode: 404, code: "unavailable" },
  ])
    assert.notEqual(ui.evidenceFailure(failure, false), "absent");
});

test("lost activation replies always get a targeted read, including from later list pages", async () => {
  const latest = record(selected, {
    status: "active",
    activatable: false,
    current: { ...selected, status: "active" },
  });
  for (const reply of [latest, record(selected), record(active), null]) {
    const calls = [];
    const result = await ui.changeAndRead(
      async (path, method) => {
        calls.push([path, method ?? "GET"]);
        if (method === "POST") throw new Error("lost");
        if (!reply) throw new Error("offline");
        return reply;
      },
      selected,
      "activate",
    );
    assert.deepEqual(calls, [
      [`/releases/${selected.id}/activate?versioned=true`, "POST"],
      [`/releases/${selected.id}/governance`, "GET"],
    ]);
    assert.equal(result.answer, null);
    assert.equal(
      result.latest,
      reply?.release_id === selected.id ? reply : null,
    );
    assert.equal(result.failure.message, "lost");
  }
});

test("a successful acknowledgement for another version still requires the correct readback", async () => {
  const latest = record(selected, {
    status: "active",
    activatable: false,
    current: { ...selected, status: "active" },
  });
  const result = await ui.changeAndRead(
    async (_path, method) => (method === "POST" ? record(active) : latest),
    selected,
    "activate",
  );
  assert.equal(result.answer, null);
  assert.equal(result.latest, latest);
  assert.ok(result.failure);
  for (const [change, status] of [
    ["quarantine", "quarantined"],
    ["restore", "published"],
    ["activate", "active"],
  ]) {
    const answer = record(selected, { status });
    const verified = await ui.changeAndRead(
      async (_path, method) => {
        if (method === "POST") return answer;
        throw new Error("unavailable");
      },
      selected,
      change,
    );
    assert.equal(verified.answer, answer);
    assert.equal(verified.latest, null);
  }
});

test("individual activation receipts stay bound to the exact confirmed submission", async () => {
  const proof = await evidence(selected);
  const legacy = {
    release_id: selected.id,
    release_digest: digest,
    total: 3,
    passed: 3,
    ran_by: "legacy-owner",
    ran_at: when,
    rerun: true,
  };
  const results = proof.run.results;
  const row = {
    ...legacy,
    ran_by: "second-owner",
    sequence: 2,
    cases_digest: proof.run.cases_digest,
    submission_digest: proof.run.results_digest,
    results_digest: await ui.sha256(results),
    results,
  };
  const history = {
    release_id: selected.id,
    release_digest: digest,
    receipts: [row, { ...row, sequence: 1, ran_by: "first-owner" }],
    legacy_totals: legacy,
    next_before: null,
  };
  const checked = await ui.checkedReplays(history, selected, proof);
  const html = ui.render(ui.h(ui.ReplayDetails, { history: checked }));
  assert.match(
    html,
    /Replay 2.*second-owner.*Replay 1.*first-owner.*Earlier activation.*legacy-owner/,
  );
  for (const patch of [
    { release_id: active.id },
    { submission_digest: digest },
    { cases_digest: digest },
    { sequence: 1 },
    { results_digest: digest },
    { rerun: false },
    { passed: 1 },
  ])
    await assert.rejects(
      ui.checkedReplays(
        { ...history, receipts: [{ ...row, ...patch }, history.receipts[1]] },
        selected,
        proof,
      ),
    );
  await assert.rejects(ui.checkedReplays(history, active, proof));
  await assert.rejects(
    ui.checkedReplays(history, selected, proof, undefined, legacy),
  );
  await assert.rejects(
    ui.checkedReplays(
      { ...history, legacy_totals: { ...legacy, release_id: active.id } },
      selected,
      proof,
    ),
  );
  const page = { ...history, receipts: [history.receipts[1]] };
  assert.equal(await ui.checkedReplays(page, selected, proof, 2), page);
  await assert.rejects(ui.checkedReplays(page, selected, proof, 3));
  const action = (recorded, checkedEvidence) =>
    ui.render(
      ui.h(ui.VerifiedActivationReplays, {
        target: selected,
        governance: record(selected, { activation_cases: recorded }),
        evidence: checkedEvidence,
      }),
    );
  assert.match(action(row, proof), /Show activation replays/);
  assert.doesNotMatch(action(row, "failed"), /Show activation replays/);
  assert.doesNotMatch(
    action({ ...row, release_id: active.id }, proof),
    /Show activation replays/,
  );
});

test("a confirmed activation updates only its exact row without dropping a page or cursor", () => {
  const rows = [active, selected].map(({ id, digest, version, status }) => ({
    release_id: id,
    digest,
    version,
    status,
    activatable: status === "published",
  }));
  const page = {
    workflow_id: selected.workflow_id,
    current: active.id,
    currentVersion: 1,
    cursor: "third-page",
    versions: rows,
  };
  const current = { ...selected, status: "active" };
  const receipt = {
    release_id: selected.id,
    release_digest: digest,
    total: 3,
    passed: 3,
    ran_by: "owner",
    ran_at: when,
    rerun: true,
  };
  const latest = record(selected, {
    status: "active",
    activatable: false,
    current,
    activation_cases: receipt,
  });
  const updated = ui.versionReadback(page, latest);
  assert.equal(updated.cursor, page.cursor);
  assert.equal(updated.current, selected.id);
  assert.equal(updated.currentVersion, selected.version);
  assert.equal(updated.versions[0], rows[0]);
  assert.equal(updated.versions[1].status, "active");
  assert.equal(updated.versions[1].activatable, false);
  assert.equal(updated.versions[1].activation_cases, receipt);
  assert.equal(rows[1].status, "published");
  for (const wrong of [
    { release_id: active.id },
    { workflow_id: "elsewhere" },
    { version: 1 },
    { release_digest: "f".repeat(64) },
  ])
    assert.equal(ui.versionReadback(page, { ...latest, ...wrong }), page);
});
