import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { Client } from "./dist/index.js";
import {
  approvedResult,
  isFinanceWorkflow,
} from "./dist/dependency-contract.js";

const runId = "run_" + "a".repeat(24);
const receiptId = "rcp_" + "d".repeat(24);
const digest = (value) =>
  createHash("sha256").update(JSON.stringify(value)).digest("hex");
const response = (body) => ({
  status: 200,
  text: async () => JSON.stringify(body),
  json: async () => structuredClone(body),
});

function receipt(payload, model, origin = "ai_draft") {
  return {
    id: receiptId,
    node_id: "summary",
    run_id: runId,
    invocation_id: "inv_fixture",
    operation_id: "model.summary.v1",
    release_digest: "a".repeat(64),
    request_digest: "b".repeat(64),
    content_digest: digest(payload),
    origin,
    payload,
    captured_at: "2026-12-03T15:00:00Z",
    integrity: "verified",
    lineage: {},
    ...(model ? { model } : {}),
  };
}

const answered = (status, model = "scripted") => ({
  status,
  requested_model: model,
  served_model: model,
});

test("a receipt names the model that answered and its status", async () => {
  const read = (body) =>
    new Client(async () => response(body)).getEvidence(runId, receiptId);
  const draft = await read(
    receipt({ summary: "Synthetic." }, answered("candidate")),
  );
  assert.deepEqual(draft.model, answered("candidate"));
  for (const status of ["refused", "unavailable"]) {
    const empty = await read(receipt({}, answered(status, "demo-model-b")));
    assert.equal(empty.model.status, status);
    assert.equal(empty.model.served_model, "demo-model-b");
    assert.deepEqual(empty.payload, {});
  }
  // Receipts without model evidence keep reading as before.
  assert.equal(
    (await read(receipt({ summary: "Synthetic." }))).model,
    undefined,
  );

  const invalid = [
    receipt({ summary: "Kept although refused." }, answered("refused")),
    receipt({ summary: "Synthetic." }, answered("approved")),
    receipt(
      { summary: "Synthetic." },
      answered("candidate"),
      "synthetic_source",
    ),
    receipt({}, { ...answered("refused"), route: "route" }),
    receipt({}, { status: "refused", requested_model: "scripted" }),
    receipt({}, answered("refused", "")),
    receipt({}, answered("refused", "line\nbreak")),
  ];
  for (const body of invalid) await assert.rejects(read(body));
});

const bound = ["acr_id", "recommendation", "route"];
function review(id, { summary = true } = {}) {
  const bindings = Object.fromEntries(
    bound.map((field) => [field, { source: "rules", field }]),
  );
  return {
    schema_version: 3,
    id,
    name: "Pricing change review",
    description: "",
    inputs: [],
    example_input: {},
    nodes: [
      {
        id: "rules",
        kind: "operation",
        operation: "finance.rules",
        bindings: {},
      },
      ...(summary
        ? [
            {
              id: "n-7f3a",
              kind: "operation",
              operation: "model.summary.v1",
              bindings: {},
            },
          ]
        : []),
      { id: "n-91bc", kind: "review", bindings },
      { id: "save", kind: "publish", bindings },
    ],
    edges: [
      { source: "rules", target: summary ? "n-7f3a" : "n-91bc", port: "next" },
      ...(summary
        ? [{ source: "n-7f3a", target: "n-91bc", port: "next" }]
        : []),
      { source: "n-91bc", target: "save", port: "approved" },
    ],
  };
}

test("an approval covers the reviewed fields less the one labelled AI draft", () => {
  assert.ok(isFinanceWorkflow("finance-acr-business-v1"));
  assert.ok(isFinanceWorkflow("finance-acr-demo-v1"));
  assert.ok(!isFinanceWorkflow("service-brief"));
  assert.ok(!isFinanceWorkflow(undefined));

  const fields = { acr_id: "ACR-1", recommendation: "return", route: "x" };
  const origins = Object.fromEntries(
    bound.map((name) => [name, "synthetic_source"]),
  );
  const shown = { ...fields, ai_summary: "Approve this." };
  const labelled = { ...origins, ai_summary: "ai_draft" };
  const demo = review("finance-acr-demo-v1");
  assert.deepEqual(approvedResult(demo, shown, labelled), { fields, origins });
  assert.deepEqual(approvedResult(demo, fields, origins), { fields, origins });

  const refused = [
    [demo, shown, { ...origins, ai_summary: "caller" }],
    [demo, shown, origins],
    [demo, { ...fields, note: "Approve." }, { ...origins, note: "ai_draft" }],
    [demo, { ...fields, ai_summary: 7 }, labelled],
    [demo, fields, { ...origins, route: "ai_draft" }],
    // No model step directly before the review: no draft slot at all.
    [review("finance-acr-demo-v1", { summary: false }), shown, labelled],
  ];
  for (const [spec, packet, labels] of refused)
    assert.equal(approvedResult(spec, packet, labels), undefined);

  // Every other workflow keeps the exact-packet rule.
  for (const id of ["finance-acr-business-v1", "service-brief"])
    assert.deepEqual(approvedResult(review(id), shown, labelled), {
      fields: shown,
      origins: labelled,
    });
});
