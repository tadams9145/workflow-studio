import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import {
  Client,
  createLoopbackTransport,
  StudioObservationAborted,
  StudioRequestError,
  StudioWaitTimeout,
} from "./dist/index.js";

const runId = "run_" + "a".repeat(24);
const releaseId = "rel_" + "b".repeat(24);
const reviewId = "rev_" + "c".repeat(24);
const receiptId = "rcp_" + "d".repeat(24);
const parentId = "rcp_" + "e".repeat(24);
const releaseDigest = "a".repeat(64);
const timestamp = "2026-11-12T01:00:00Z";
const digest = (text) => createHash("sha256").update(text).digest("hex");
const response = (body, status = 200) => ({
  status,
  json: async () => structuredClone(body),
});
const wireResponse = (body) => ({
  status: 200,
  text: async () => body,
  json: async () => JSON.parse(body),
});

const payload = String.raw`{"10":-0.0,"2":1.0,"delta":[1e-07,0.0001,5e-324],"label":"caf\u00e9\u007f\ud83e\uddea","\ue000":1,"\ud800\udc00":2}`;
function receipt(id = receiptId, nextId = null) {
  return {
    id,
    node_id: "lookup",
    run_id: runId,
    invocation_id: "inv_fixture",
    operation_id: "fixture.v1",
    release_digest: releaseDigest,
    request_digest: "b".repeat(64),
    content_digest: digest("{}"),
    origin: "fixture",
    payload: {},
    captured_at: timestamp,
    integrity: "verified",
    lineage: nextId
      ? {
          reference: {
            receipt_id: nextId,
            source: "lookup",
            field: "key",
            path: [],
            value_digest: "c".repeat(64),
            origin: "fixture",
          },
        }
      : {},
  };
}

const pending = {
  id: runId,
  workflow_name: "Synthetic",
  release_id: releaseId,
  release_digest: releaseDigest,
  version: 1,
  status: "running",
  inputs: {},
  steps: [],
  receipts: {},
  result: null,
  reason: null,
  created_at: timestamp,
  finished_at: null,
};
const completed = {
  ...pending,
  status: "completed",
  finished_at: timestamp,
  receipts: { lookup: receiptId },
  result: { fields: {}, origins: {}, receipt_id: receiptId, review: "pending" },
};

test("receipt hashes match Python JSON for Unicode, keys, and preserved numeric tokens", async () => {
  const source = {
    ...receipt(),
    content_digest: digest(payload),
    payload: null,
  };
  const rawPayload = payload
    .replace("1.0", "1e0")
    .replace("1e-07", "0.0000001")
    .replace(String.raw`caf\u00e9\u007f\ud83e\uddea`, "café\u007f🧪");
  let wire = JSON.stringify(source).replace(
    '"payload":null',
    '"payload":' + rawPayload,
  );
  const client = new Client(async () => wireResponse(wire));
  const result = await client.getEvidence(runId, receiptId);
  assert.equal(result.payload.label, "café\u007f🧪");
  assert.ok(Object.is(result.payload["10"], -0));

  for (const changed of [
    wire.replace('"2":1e0', '"2":1'),
    wire.replace('"10":-0.0', '"10":0.0'),
    wire.replace('"delta":[0.0000001', '"delta":[0.0000002'),
  ]) {
    const invalid = new Client(async () => wireResponse(changed));
    await assert.rejects(
      invalid.evidence(runId, receiptId),
      (error) =>
        error.code === "receipt_digest_mismatch" &&
        error.outcome === "read_only",
    );
  }
  wire = wire.replace('"lineage":{}', '"lineage":{"bad":{"receipt_id":[]}}');
  await assert.rejects(client.evidence(runId, receiptId), StudioRequestError);
});

test("review packets reject tampering even when status and declared digest agree", async () => {
  const fields = { 10: null, 2: null };
  const packet = {
    created_at: timestamp,
    evidence_max_age_seconds: 120,
    expires_at: "2026-11-12T02:00:00Z",
    fields,
    id: reviewId,
    node_id: "review",
    origins: { 10: "fixture", 2: "fixture" },
    receipt_digests: { [receiptId]: "b".repeat(64) },
    release_digest: releaseDigest,
    release_id: releaseId,
    run_id: runId,
    schema_version: 1,
    submitter: "author",
    workflow_id: "test-workflow",
  };
  const serialized = JSON.stringify(packet)
    .replace('"fields":{"2":null,"10":null}', '"fields":{"10":-0.0,"2":1.0}')
    .replace(
      '"origins":{"2":"fixture","10":"fixture"}',
      '"origins":{"10":"fixture","2":"fixture"}',
    );
  const packetDigest = digest(serialized);
  let wire = `{"packet":${serialized},"packet_digest":"${packetDigest}","status":"pending","decision":null}`;
  const client = new Client(async () => wireResponse(wire));
  assert.equal((await client.getReview(reviewId)).packet_digest, packetDigest);
  wire = wire.replace('"2":1.0', '"2":1.1');
  await assert.rejects(
    client.getReview(reviewId),
    (error) =>
      error.code === "packet_digest_mismatch" && error.outcome === "read_only",
  );
  const body = {
    packet_digest: packetDigest,
    decision: "reject",
    reason: "Fixture",
    idempotency_key: "reject-sdk05",
  };
  await assert.rejects(
    client.decideReview(reviewId, body),
    (error) =>
      error.code === "packet_digest_mismatch" &&
      error.outcome === "unknown" &&
      error.requestKey === body.idempotency_key,
  );
});

test("loopback transport scopes cookies, rotates fixture identity, and owns lifecycle", async () => {
  const seen = [];
  const fetch = async (url, options) => {
    seen.push({ url, options, cookie: options.headers.get("cookie") });
    if (url.endsWith("/identity"))
      return Response.json(
        { csrf: "reviewer-csrf" },
        {
          headers: {
            "Set-Cookie":
              "studio_session=reviewer; Path=/; Max-Age=3600; HttpOnly",
          },
        },
      );
    if (url.endsWith("/session")) {
      const headers = new Headers();
      headers.append(
        "Set-Cookie",
        "studio_session=author; Path=/; Max-Age=3600; HttpOnly",
      );
      headers.append(
        "Set-Cookie",
        "studio_session=foreign; Domain=example.test; Path=/",
      );
      headers.append(
        "Set-Cookie",
        "studio_session=other_path; Path=/elsewhere",
      );
      headers.append("Set-Cookie", "ignored=secret; Path=/");
      return Response.json({ csrf: "author-csrf" }, { headers });
    }
    return Response.json([], {
      headers: { "Set-Cookie": "studio_session=unsolicited; Path=/" },
    });
  };
  for (const url of [
    "http://localhost:8765",
    "http://127.0.0.1",
    "http://127.0.0.1:80",
    "http://127.0.0.1:65536",
    "https://127.0.0.1:8765",
    "http://user@127.0.0.1:8765",
    "http://127.0.0.1:8765/api",
    "http://127.0.0.1:8765?redirect=1",
    "http://127.1:8765",
  ])
    assert.throws(
      () => createLoopbackTransport(url, { fetch }),
      StudioRequestError,
    );
  const transport = createLoopbackTransport("http://127.0.0.1:8765", { fetch });
  const client = new Client(transport);
  await client.connect();
  await client.signInFixture("synthetic-access-code");
  await client.history();
  await client.history();
  const other = new Client(
    createLoopbackTransport("http://[::1]:8766", { fetch }),
  );
  await other.history();
  assert.deepEqual(
    seen.map(({ cookie }) => cookie),
    [
      null,
      "studio_session=author",
      "studio_session=reviewer",
      "studio_session=reviewer",
      null,
    ],
  );
  assert.equal(seen[1].options.headers.get("x-studio-csrf"), "author-csrf");
  assert.equal(seen[2].options.headers.get("x-studio-csrf"), "reviewer-csrf");
  assert.ok(
    seen.every(
      ({ options }) =>
        options.redirect === "error" && options.credentials === "omit",
    ),
  );
  await assert.rejects(
    transport("/api/../other", {
      method: "GET",
      headers: {},
      redirect: "error",
    }),
    (error) => error.outcome === "not_sent",
  );
  client.close();
  client.close();
  await assert.rejects(
    client.history(),
    (error) => error.outcome === "not_sent",
  );
  assert.equal(seen.length, 5);
  other.close();
});

test("loopback transport rejects redirects and times out through body consumption without retry", async () => {
  let calls = 0;
  let signal;
  const fetch = async (_url, options) => {
    signal = options.signal;
    if (++calls === 1)
      return Response.redirect("http://example.test/destination", 307);
    return new Response(
      new ReadableStream({ pull: () => new Promise(() => {}) }),
    );
  };
  const client = new Client(
    createLoopbackTransport("http://127.0.0.1:8765", { timeoutMs: 25, fetch }),
  );
  await assert.rejects(
    client.submitRun(releaseId, {}, "redirect-key"),
    (error) =>
      error.code === "transport_error" &&
      error.requestKey === "redirect-key" &&
      error.outcome === "unknown",
  );
  assert.equal(calls, 1);
  await assert.rejects(
    client.history(),
    (error) =>
      error.code === "transport_error" && error.outcome === "read_only",
  );
  assert.equal(calls, 2);
  assert.equal(signal.aborted, true);
  client.close();
});

test("structured request errors allow known codes and bound locations only", async () => {
  let code = "invalid_inputs";
  let status = 422;
  let field = "case_id";
  let node = "marker_node";
  const client = new Client(async () =>
    response({ code, message: "PRIVATE-MARKER", field, node_id: node }, status),
  );
  await assert.rejects(
    client.submitRun(releaseId, { case_id: "synthetic" }, "submit-key"),
    (error) =>
      error.code === "invalid_inputs" &&
      error.statusCode === 422 &&
      error.field === "case_id" &&
      error.nodeId === undefined &&
      error.outcome === "rejected" &&
      error.requestKey === "submit-key" &&
      !error.message.includes("PRIVATE-MARKER"),
  );
  code = "invalid_inputs";
  status = 500;
  field = "private_marker";
  await assert.rejects(
    client.submitRun(releaseId, {}, "submit-key"),
    (error) =>
      error.code === "request_failed" &&
      error.outcome === "unknown" &&
      error.field === undefined,
  );
  code = "outcome_unknown";
  status = 422;
  await assert.rejects(
    client.submitRun(releaseId, {}, "submit-key"),
    (error) => error.code === "outcome_unknown" && error.outcome === "unknown",
  );
  code = "draft_conflict";
  status = 409;
  node = "visible";
  await assert.rejects(
    client.save({ id: "fixture", nodes: [{ id: "visible" }] }, 0),
    (error) => error.code === "draft_conflict" && error.nodeId === "visible",
  );
});

test("watch yields only changed states and can stop an in-flight read with AbortSignal", async () => {
  const calls = [];
  const states = [pending, pending, completed];
  const client = new Client(async (path, options) => {
    calls.push({ path, method: options.method });
    return response(states.shift());
  });
  const results = [];
  for await (const run of client.watchRun(runId, { intervalMs: 10 }))
    results.push(run.status);
  assert.deepEqual(results, ["running", "completed"]);
  assert.equal(calls.length, 3);
  assert.ok(
    calls.every(
      ({ path, method }) => method === "GET" && path === `/api/runs/${runId}`,
    ),
  );

  const controller = new AbortController();
  let observed;
  const waiting = new Client(async (_path, options) => {
    observed = options.signal;
    return new Promise(() => {});
  });
  const iteration = waiting
    .watchRun(runId, { signal: controller.signal })
    .next();
  controller.abort("PRIVATE-ABORT");
  await assert.rejects(
    iteration,
    (error) =>
      error instanceof StudioObservationAborted &&
      error.runId === runId &&
      !error.message.includes("PRIVATE-ABORT"),
  );
  assert.equal(observed.aborted, true);
  await assert.rejects(
    waiting.watchRun(runId, { timeoutMs: 5 }).next(),
    StudioWaitTimeout,
  );
  const limited = new Client(async () => response(pending)).watchRun(runId, {
    maxPolls: 1,
  });
  assert.equal((await limited.next()).value.status, "running");
  await assert.rejects(limited.next(), StudioWaitTimeout);
});

test("evidence trace verifies receipts, bounds reads, and reports cycles", async () => {
  const seen = [];
  const client = new Client(async (path, options) => {
    assert.equal(options.method, "GET");
    const id = path.split("/").at(-1);
    seen.push(id);
    return response(
      id === receiptId
        ? receipt(receiptId, parentId)
        : receipt(parentId, receiptId),
    );
  });
  const trace = await client.traceEvidence(runId, receiptId);
  assert.deepEqual(seen, [receiptId, parentId]);
  assert.deepEqual(
    trace.receipts.map((item) => item.id),
    seen,
  );
  assert.deepEqual(trace.cycles, [receiptId]);
  assert.equal(trace.truncated, false);
  const bounded = await client.traceEvidence(runId, receiptId, { maxDepth: 0 });
  assert.deepEqual(
    bounded.receipts.map((item) => item.id),
    [receiptId],
  );
  assert.equal(bounded.truncated, true);
  assert.deepEqual(bounded.cycles, []);
});

test("authoring endpoint parity binds response identities and keeps approvals separate", async () => {
  const operation = {
    id: "fixture.v1",
    label: "Fixture",
    description: "",
    connection: "synthetic-fixture",
    inputs: [],
    outputs: [],
    example_input: {},
    fixture_response: {},
  };
  const pack = {
    id: "fixture-pack",
    version: "1.0.0",
    operations: [operation],
  };
  const spec = {
    id: "fixture-workflow",
    name: "Fixture",
    description: "",
    schema_version: 1,
    nodes: [],
    edges: [],
    inputs: [],
    example_input: {},
  };
  const draft = { spec, revision: 1, saved_at: timestamp };
  const workflow = JSON.stringify(spec, Object.keys(spec).sort());
  const content = `{"operations":[],"tests":[],"workflow":${workflow}}`;
  const bundle = {
    format: "workflow-studio.bundle",
    version: 1,
    content: JSON.parse(content),
    digest: digest(content),
  };
  const seen = [];
  const client = new Client(async (path, options) => {
    seen.push([options.method, path]);
    switch (path) {
      case "/api/catalog":
        return response([
          {
            operation,
            status: "draft",
            request_schema: {},
            response_schema: {},
            endpoint: "POST /synthetic/operations/fixture.v1",
          },
        ]);
      case "/api/operations":
        return response({ operation, status: "draft" }, 201);
      case "/api/connectors":
        return response(
          {
            id: pack.id,
            version: pack.version,
            operations: [operation.id],
            status: "draft",
          },
          201,
        );
      case "/api/validate":
        return response({ valid: true, issues: [] });
      case "/api/runs?limit=50":
        return response([
          {
            id: runId,
            workflow_name: "Synthetic",
            version: 1,
            status: "completed",
            created_at: timestamp,
            reason: null,
          },
        ]);
      case "/api/workflows/fixture-workflow/bundle":
        return response(bundle);
      case "/api/imports":
        assert.deepEqual(JSON.parse(JSON.parse(options.body).document), bundle);
        return response(draft, 201);
      default:
        throw new Error("Unexpected call");
    }
  });
  assert.equal((await client.catalog())[0].operation.id, operation.id);
  assert.equal((await client.register(operation)).status, "draft");
  assert.equal(
    (await client.registerConnector(pack)).operations[0],
    operation.id,
  );
  assert.equal((await client.validate(spec)).valid, true);
  assert.equal((await client.history())[0].id, runId);
  assert.deepEqual(
    await client.importBundle(await client.exportBundle(spec.id)),
    draft,
  );
  assert.equal(seen.length, 7);
  assert.ok(seen.every(([, path]) => !path.endsWith("/approve")));
  bundle.digest = "0".repeat(64);
  await assert.rejects(client.exportBundle(spec.id), StudioRequestError);
});

test("review time boundaries preserve microseconds and reject invalid dates", async () => {
  const packet = {
    created_at: "2026-11-12T01:00:00.123456+00:00",
    evidence_max_age_seconds: 120,
    expires_at: "2026-11-12T01:01:00.123456+00:00",
    fields: {},
    id: reviewId,
    node_id: "review",
    origins: {},
    receipt_digests: {},
    release_digest: releaseDigest,
    release_id: releaseId,
    run_id: runId,
    schema_version: 1,
    submitter: "author",
    workflow_id: "test-workflow",
  };
  const decision = {
    id: "dec_" + "e".repeat(24),
    reviewer: "reviewer",
    role: "reviewer",
    decided_at: "2026-11-12T02:01:00.123455+01:00",
    decision: "approve",
    reason: "Fixture",
    idempotency_key: "boundary-key",
  };
  const client = new Client(async () => {
    const packet_digest = digest(JSON.stringify(packet));
    return response({
      packet,
      packet_digest,
      status: "approved",
      decision: { ...decision, packet_digest },
    });
  });
  assert.equal((await client.getReview(reviewId)).status, "approved");
  decision.decided_at = "2026-11-12T02:01:00.123456+01:00";
  await assert.rejects(client.getReview(reviewId), StudioRequestError);
  decision.decided_at = "2026-11-12T01:00:00.123455Z";
  await assert.rejects(client.getReview(reviewId), StudioRequestError);
  decision.decided_at = "2026-11-12T01:00:00.123456Z";
  packet.expires_at = "2026-11-12T01:01:00.123455Z";
  await assert.rejects(client.getReview(reviewId), StudioRequestError);
  packet.expires_at = "2026-11-13T01:00:00.123457Z";
  await assert.rejects(client.getReview(reviewId), StudioRequestError);
  packet.created_at = "2026-02-30T01:00:00.123456Z";
  packet.expires_at = "2026-03-02T01:01:00.123456Z";
  decision.decided_at = "2026-03-02T01:00:00.123456Z";
  await assert.rejects(client.getReview(reviewId), StudioRequestError);
});
