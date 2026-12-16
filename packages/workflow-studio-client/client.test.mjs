import assert from "node:assert/strict";
import test from "node:test";
import { createHash } from "node:crypto";
import { canonicalJson } from "./dist/canonical.js";
import { Client, StudioRequestError } from "./dist/index.js";

const runId = `run_${"a".repeat(24)}`,
  releaseId = `rel_${"b".repeat(24)}`,
  receiptId = `rcp_${"c".repeat(24)}`;
const run = {
  id: runId,
  release_id: releaseId,
  release_digest: "f".repeat(64),
  inputs: { supplier_id: "SUP-01" },
  workflow_name: "Synthetic",
  version: 1,
  status: "completed",
  created_at: "2026-11-10T00:00:00Z",
  finished_at: "2026-11-10T00:00:01Z",
  steps: [],
  receipts: { save: receiptId },
  result: {
    fields: { message: "synthetic" },
    origins: { message: "synthetic_source" },
    receipt_id: receiptId,
    review: "pending",
  },
  reason: null,
};
const response = (value, status = 200) => ({
  status,
  json: async () => structuredClone(value),
});
test("relative paths, explicit session and replay key", async () => {
  const seen = [];
  const client = new Client(async (path, options) => {
    seen.push({ path, options });
    return response(path === "/api/session" ? { csrf: "synthetic-csrf" } : run);
  });
  await client.connect();
  assert.equal(
    (await client.run(releaseId, { supplier_id: "SUP-01" }, "explicit-key-01"))
      .id,
    runId,
  );
  assert.equal(seen[1].path, "/api/runs");
  assert.equal(seen[1].options.redirect, "error");
  assert.equal(seen[1].options.headers["x-studio-csrf"], "synthetic-csrf");
  assert.equal(
    JSON.parse(seen[1].options.body).idempotency_key,
    "explicit-key-01",
  );
});
test("path injection is refused before transport", async () => {
  let calls = 0;
  const client = new Client(async () => {
    calls++;
    return response(run);
  });
  for (const value of [
    "../runs",
    "https://invalid.example",
    "x?team=other",
    "x%2fy",
  ])
    await assert.rejects(client.inspect(value), StudioRequestError);
  assert.equal(calls, 0);
});
test("lost response retains key and does not retry or leak transport text", async () => {
  let calls = 0;
  const client = new Client(async () => {
    calls++;
    throw new StudioRequestError("SENSITIVE-MARKER");
  });
  await assert.rejects(
    client.run(releaseId, {}, "retained-key-01"),
    (error) =>
      error.requestKey === "retained-key-01" &&
      !error.message.includes("SENSITIVE-MARKER"),
  );
  assert.equal(calls, 1);
});
test("nonfinite and executable objects are refused before transport", async () => {
  let calls = 0;
  const client = new Client(async () => {
    calls++;
    return response(run);
  });
  for (const input of [
    { value: NaN },
    { value: Infinity },
    { value: new Date() },
    { value: () => "secret" },
    JSON.parse('{"__proto__":{"admin":true}}'),
  ])
    await assert.rejects(
      client.run(releaseId, input, "invalid-input-01"),
      StudioRequestError,
    );
  assert.equal(calls, 0);
});
test("substituted run, receipt and malformed release are rejected", async () => {
  let value = { ...run, id: `run_${"d".repeat(24)}` };
  const client = new Client(async () => response(value));
  await assert.rejects(client.inspect(runId), StudioRequestError);
  value = { ...run, release_id: `rel_${"d".repeat(24)}` };
  await assert.rejects(
    client.run(releaseId, {}, "substitution-01"),
    StudioRequestError,
  );
  value = {
    id: receiptId,
    run_id: `run_${"d".repeat(24)}`,
    payload: {},
    lineage: {},
    content_digest: "hash",
    operation_id: "fixture.v1",
  };
  await assert.rejects(client.evidence(runId, receiptId), StudioRequestError);
  value = {
    id: releaseId,
    workflow_id: "sample",
    version: true,
    digest: "hash",
  };
  await assert.rejects(client.publish("sample", 1), StudioRequestError);
});
test("redirect and error responses are bounded", async () => {
  for (const status of [302, 403, 500]) {
    const client = new Client(async () =>
      response({ message: "SENSITIVE-MARKER" }, status),
    );
    await assert.rejects(
      client.inspect(runId),
      (error) =>
        error.statusCode === status &&
        !error.message.includes("SENSITIVE-MARKER"),
    );
  }
});
test("inconsistent completed and blocked records are refused", async () => {
  for (const value of [
    { ...run, result: null },
    { ...run, status: "blocked" },
    { ...run, result: { ...run.result, origins: {} } },
    { ...run, version: 1.5 },
    { ...run, status: ["blocked"], result: null },
    {
      ...run,
      status: "running",
      result: null,
      finished_at: null,
      reason: { code: "stale_source", message: "stale" },
    },
    { ...run, finished_at: null },
    { ...run, secret: "SENSITIVE-MARKER" },
  ]) {
    const client = new Client(async () => response(value));
    await assert.rejects(client.inspect(runId), StudioRequestError);
  }
});
test("bundle import validates data before serialization", async () => {
  let calls = 0;
  let executed = 0;
  const client = new Client(async () => {
    calls++;
    return response({});
  });
  const transforming = [];
  Object.defineProperty(transforming, "toJSON", {
    value: () => {
      executed++;
      return null;
    },
  });
  const getter = {
    get value() {
      executed++;
      return null;
    },
  };
  for (const value of [NaN, Infinity, transforming, getter]) {
    const bundle = {
      content: { workflow: { id: "sample", example_input: { value } } },
    };
    await assert.rejects(client.importBundle(bundle), StudioRequestError);
  }
  assert.equal(calls, 0);
  assert.equal(executed, 0);
});
test("run rejects same-release input substitution and preserves replay key", async () => {
  let value = { ...run, inputs: { supplier_id: "SENSITIVE-MARKER" } };
  const client = new Client(async () => response(value));
  await assert.rejects(
    client.run(releaseId, { supplier_id: "SUP-01" }, "input-substitution"),
    (error) =>
      error instanceof StudioRequestError &&
      error.requestKey === "input-substitution" &&
      !error.message.includes("SENSITIVE-MARKER"),
  );
  value = { ...run, inputs: { profile: { b: 1, a: [2] } } };
  assert.equal(
    (
      await client.run(
        releaseId,
        { profile: { a: [2], b: 1 } },
        "input-equivalent",
      )
    ).id,
    runId,
  );
});
test("approval and evidence reject substituted state", async () => {
  let value = { operation: { id: "fixture.v1" }, status: "draft" };
  const client = new Client(async () => response(value));
  await assert.rejects(client.approveFixture("fixture.v1"), StudioRequestError);
  value = {
    id: receiptId,
    run_id: runId,
    node_id: "lookup",
    invocation_id: "inv_synthetic",
    payload: {},
    lineage: {},
    content_digest: "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
    request_digest: "e".repeat(64),
    release_digest: run.release_digest,
    operation_id: "fixture.v1",
    origin: "synthetic_source",
    captured_at: run.finished_at,
    integrity: "unverified",
  };
  await assert.rejects(client.evidence(runId, receiptId), StudioRequestError);
  value.integrity = "verified";
  assert.equal((await client.evidence(runId, receiptId)).id, receiptId);
});

test("durable submit and bounded wait never resubmit accepted work", async () => {
  const queued = {
    ...run,
    status: "queued",
    result: null,
    receipts: {},
    finished_at: null,
    execution: {
      mode: "durable",
      attempt: 0,
      max_attempts: 3,
      next_node: "case",
      step_attempts: {},
      events: [
        { sequence: 1, code: "submitted", time: "2026-11-11T00:00:00Z" },
      ],
    },
  };
  const seen = [];
  const client = new Client(async (path, options) => {
    seen.push({ path, method: options.method });
    return response(queued, path === "/api/submissions" ? 202 : 200);
  });
  assert.equal(
    (await client.submitRun(releaseId, run.inputs, "durable-key-001")).status,
    "queued",
  );
  await assert.rejects(
    client.waitForRun(runId, 0),
    (error) => error.name === "StudioWaitTimeout" && error.runId === runId,
  );
  assert.equal(seen.filter((x) => x.method === "POST").length, 1);
  assert.equal(seen[0].path, "/api/submissions");
  for (const mutation of [
    { execution: undefined },
    { finished_at: "premature" },
    { result: run.result },
    { execution: { ...queued.execution, attempt: 4 } },
  ]) {
    const invalid = new Client(async () =>
      response({ ...queued, ...mutation }),
    );
    await assert.rejects(
      invalid.submitRun(releaseId, run.inputs, "durable-key-002"),
      (error) =>
        error instanceof StudioRequestError &&
        error.requestKey === "durable-key-002",
    );
  }
});

test("durable response loss preserves explicit replay key without retry", async () => {
  let calls = 0;
  const client = new Client(async () => {
    calls++;
    throw Error("SENSITIVE-DURABLE");
  });
  await assert.rejects(
    client.submitRun(releaseId, {}, "lost-durable-001"),
    (error) =>
      error.requestKey === "lost-durable-001" &&
      !error.message.includes("SENSITIVE-DURABLE"),
  );
  assert.equal(calls, 1);
  for (const timeout of [-1, NaN, Infinity, 300001])
    await assert.rejects(client.waitForRun(runId, timeout), StudioRequestError);
  assert.equal(calls, 1);
});

const reviewId = `rev_${"d".repeat(24)}`;
const review = {
  packet: {
    schema_version: 1,
    id: reviewId,
    run_id: runId,
    workflow_id: "service-review",
    release_id: releaseId,
    release_digest: "f".repeat(64),
    node_id: "review",
    submitter: "author",
    fields: { summary: "Synthetic draft" },
    origins: { summary: "ai_draft" },
    receipt_digests: { [receiptId]: "a".repeat(64) },
    created_at: "2026-11-10T00:00:00Z",
    expires_at: "2026-11-10T01:00:00Z",
    evidence_max_age_seconds: 86400,
  },
  packet_digest: "1befb1f4d4abdb517a9cc26605a92c891891fe9d9b35e2f8076cc546fdefee25",
  status: "pending",
  decision: null,
};
const decisionRequest = {
  packet_digest: review.packet_digest,
  decision: "approve",
  reason: "Reviewed synthetic evidence",
  idempotency_key: "review-key-001",
};
const decidedReview = {
  ...review,
  status: "approved",
  decision: {
    id: `dec_${"e".repeat(24)}`,
    reviewer: "reviewer",
    role: "reviewer",
    decided_at: "2026-11-10T00:01:00Z",
    ...decisionRequest,
  },
};
test("review packet, fixture sign-in, and decision use scoped public contracts", async () => {
  const seen = [];
  const client = new Client(async (path, options) => {
    seen.push({ path, options });
    return response(
      path === "/api/session/identity"
        ? { csrf: "new-fixture-csrf" }
        : path.endsWith("/decisions")
          ? decidedReview
          : path === "/api/reviews?limit=50"
            ? [review]
            : review,
    );
  });
  await client.signInFixture("synthetic-fixture-access-code");
  assert.equal((await client.reviews()).length, 1);
  assert.equal((await client.getReview(reviewId)).packet.id, reviewId);
  assert.equal(
    (await client.decideReview(reviewId, decisionRequest)).decision.reviewer,
    "reviewer",
  );
  assert.equal(
    seen.at(-1).options.headers["x-studio-csrf"],
    "new-fixture-csrf",
  );
  assert.deepEqual(JSON.parse(seen.at(-1).options.body), decisionRequest);
});
test("hosted review object IDs remain distinct from workflow and node identifiers", async () => {
  const submitter = "10000000-0000-4000-8000-000000000001";
  const reviewer = "20000000-0000-4000-8000-000000000002";
  async function read(overrides = {}) {
    const packet = { ...review.packet, submitter, ...overrides };
    const packet_digest = createHash("sha256").update(canonicalJson(packet)).digest("hex");
    const decision = { ...decidedReview.decision, reviewer, packet_digest };
    return new Client(async () =>
      response({ ...decidedReview, packet, packet_digest, decision }),
    ).getReview(reviewId);
  }
  assert.equal((await read()).decision.reviewer, reviewer);
  await assert.rejects(read({ workflow_id: submitter }), StudioRequestError);
  await assert.rejects(read({ node_id: submitter }), StudioRequestError);
});
test("mismatched and malformed review decisions are refused", async () => {
  const cases = [
    { ...review, packet: { ...review.packet, id: `rev_${"e".repeat(24)}` } },
    { ...review, packet: { ...review.packet, origins: {} } },
    {
      ...review,
      packet: {
        ...review.packet,
        receipt_digests: { "../private": "a".repeat(64) },
      },
    },
    { ...review, packet: { ...review.packet, expires_at: "invalid" } },
    { ...review, status: "approved" },
    {
      ...decidedReview,
      decision: { ...decidedReview.decision, reviewer: "author" },
    },
    {
      ...decidedReview,
      decision: { ...decidedReview.decision, packet_digest: "c".repeat(64) },
    },
    { ...decidedReview, decision: { ...decidedReview.decision, reason: " " } },
  ];
  for (const value of cases) {
    const client = new Client(async () => response(value));
    await assert.rejects(client.getReview(reviewId), StudioRequestError);
  }
  const client = new Client(async () =>
    response({
      ...decidedReview,
      decision: {
        ...decidedReview.decision,
        idempotency_key: "substituted-key",
      },
    }),
  );
  await assert.rejects(
    client.decideReview(reviewId, decisionRequest),
    (error) => error.requestKey === decisionRequest.idempotency_key,
  );
});
test("lost decision response retains caller key and never retries automatically", async () => {
  let calls = 0;
  const client = new Client(async () => {
    calls++;
    throw Error("SENSITIVE-MARKER");
  });
  await assert.rejects(
    client.decideReview(reviewId, decisionRequest),
    (error) =>
      error.requestKey === decisionRequest.idempotency_key &&
      !error.message.includes("SENSITIVE"),
  );
  assert.equal(calls, 1);
});
test("unsafe decision bodies are rejected before transport", async () => {
  let calls = 0;
  const client = new Client(async () => {
    calls++;
    return response(decidedReview);
  });
  for (const request of [
    { ...decisionRequest, reviewer: "admin" },
    { ...decisionRequest, reason: " " },
    { ...decisionRequest, decision: "resume" },
    { ...decisionRequest, packet_digest: "invalid" },
  ])
    await assert.rejects(
      client.decideReview(reviewId, request),
      StudioRequestError,
    );
  assert.equal(calls, 0);
});
test("waiting and rejected review states stop polling; inconsistent bindings fail", async () => {
  const waiting = {
    ...run,
    status: "awaiting_review",
    result: null,
    finished_at: null,
    approval: {
      review_id: reviewId,
      packet_digest: review.packet_digest,
      status: "pending",
    },
    execution: {
      mode: "durable",
      attempt: 1,
      max_attempts: 6,
      next_node: "review",
      step_attempts: {},
      events: [],
    },
  };
  let value = waiting,
    calls = 0;
  const client = new Client(async () => {
    calls++;
    return response(value);
  });
  assert.equal((await client.waitForRun(runId, 0)).status, "awaiting_review");
  assert.equal(calls, 1);
  value = {
    ...waiting,
    status: "rejected",
    finished_at: "2026-11-10T00:10:00Z",
    approval: { ...waiting.approval, status: "rejected" },
  };
  assert.equal((await client.waitForRun(runId, 0)).status, "rejected");
  for (const malformed of [
    { ...waiting, approval: null },
    { ...waiting, approval: { ...waiting.approval, status: "approved" } },
    { ...value, execution: undefined },
    {
      ...waiting,
      execution: { ...waiting.execution, attempt: 4, max_attempts: 3 },
    },
  ]) {
    value = malformed;
    await assert.rejects(client.inspect(runId), StudioRequestError);
  }
});

const localDecisionTime = Date.parse("2026-11-10T00:01:00");
for (const [name, value] of [
  ["array-valued packet status", { ...review, status: ["pending"] }],
  [
    "array-valued decision action",
    {
      ...decidedReview,
      status: "rejected",
      decision: { ...decidedReview.decision, decision: ["reject"] },
    },
  ],
  [
    "decision time without timezone",
    {
      ...decidedReview,
      packet: {
        ...decidedReview.packet,
        created_at: new Date(localDecisionTime - 60000).toISOString(),
        expires_at: new Date(localDecisionTime + 3600000).toISOString(),
      },
      decision: {
        ...decidedReview.decision,
        decided_at: "2026-11-10T00:01:00",
      },
    },
  ],
]) {
  test(`pilot: rejects ${name}`, async () => {
    const client = new Client(async () => response(value));
    await assert.rejects(client.getReview(reviewId), StudioRequestError);
  });
}

test("pilot: completed review results cannot contradict approval metadata", async () => {
  for (const status of [
    "pending",
    "approved",
    "rejected",
    "expired",
    ["pending"],
  ]) {
    const value = {
      ...run,
      approval: {
        review_id: reviewId,
        packet_digest: review.packet_digest,
        status,
      },
    };
    const client = new Client(async () => response(value));
    await assert.rejects(client.inspect(runId), StudioRequestError);
  }
  const approved = {
    ...run,
    result: { ...run.result, review: "approved" },
    approval: {
      review_id: reviewId,
      packet_digest: review.packet_digest,
      status: "approved",
    },
  };
  const client = new Client(async () => response(approved));
  assert.equal((await client.inspect(runId)).result.review, "approved");
});

test("pilot: an in-flight decision retains its original body and replay key", async () => {
  const request = { ...decisionRequest };
  let calls = 0;
  const client = new Client(async (_path, options) => {
    calls++;
    const sent = JSON.parse(options.body);
    request.reason = "Changed after dispatch";
    request.idempotency_key = "changed-request-001";
    return response({
      ...decidedReview,
      decision: { ...decidedReview.decision, ...sent },
    });
  });
  const value = await client.decideReview(reviewId, request);
  assert.equal(value.decision.reason, decisionRequest.reason);
  assert.equal(calls, 1);
  const uncertain = { ...decisionRequest };
  const failing = new Client(async () => {
    uncertain.idempotency_key = "changed-request-002";
    throw Error("SENSITIVE-TRANSPORT");
  });
  await assert.rejects(
    failing.decideReview(reviewId, uncertain),
    (error) =>
      error.requestKey === decisionRequest.idempotency_key &&
      !error.message.includes("SENSITIVE"),
  );
});
