import assert from "node:assert/strict";
import test from "node:test";
import {
  Client,
  createLoopbackTransport,
  createOpenTelemetryInstrumentation,
  createSimulationTransport,
  simulateEventDelivery,
  simulationResponse,
  StudioObservationAborted,
} from "./dist/index.js";

const runId = "run_" + "a".repeat(24);
const releaseId = "rel_" + "b".repeat(24);
const releaseDigest = "c".repeat(64);
const time = "2026-11-12T00:00:00.000123Z";
const base = "/api/runs/" + runId + "/events?limit=";
const identity = {
  run_id: runId,
  release_id: releaseId,
  release_digest: releaseDigest,
};
const event = (sequence, changes = {}) => ({
  ...identity,
  event_id: "evt_" + sequence.toString(16).padStart(24, "0"),
  sequence,
  time,
  type: "worker_started",
  status: "running",
  ...changes,
});
const page = (events, next_cursor, has_more = false, changes = {}) => ({
  ...identity,
  schema_version: 1,
  events,
  next_cursor,
  has_more,
  ...changes,
});
const reply = (value) => simulationResponse(JSON.stringify(value));
const read = (path, value) => ({ method: "GET", path, response: reply(value) });

test("pages resume from a saved cursor and independent consumers retain their positions", async () => {
  const first = page([event(70), event(71)], "next_71", true);
  const final = page([event(72)], "next_72");
  const tail = page([], "next_72");
  const simulation = createSimulationTransport([
    read(base + "2", first),
    read(base + "2&cursor=next_71", final),
    read(base + "2&cursor=next_72", tail),
    read(base + "2", first),
  ]);
  const client = new Client(simulation.transport);
  const iterator = client.eventPages(runId, { limit: 2, maxPages: 1 });
  assert.deepEqual((await iterator.next()).value, first);
  assert.equal((await iterator.next()).done, true);
  client.close();
  const reopened = new Client(simulation.transport);
  for await (const resumed of reopened.eventPages(runId, {
    limit: 2,
    cursor: first.next_cursor,
  }))
    assert.deepEqual(resumed, final);
  assert.deepEqual(
    await reopened.getRunEvents(runId, { limit: 2, cursor: final.next_cursor }),
    tail,
  );
  assert.deepEqual(await reopened.getRunEvents(runId, { limit: 2 }), first);
  simulation.assertComplete();
});

test("rejects malformed, substituted, payload-bearing, duplicate and noncontiguous event pages", async () => {
  const valid = page([event(1), event(2)], "next");
  const wrongRelease = "rel_" + "d".repeat(24);
  for (const value of [
    { ...valid, payload: {} },
    { ...valid, run_id: "run_" + "d".repeat(24) },
    { ...valid, release_digest: "untrusted" },
    { ...valid, schema_version: 2 },
    { ...valid, next_cursor: "https://outside.invalid" },
    { ...valid, events: [event(1, { release_id: wrongRelease })] },
    { ...valid, events: [event(1, { payload: {} })] },
    { ...valid, events: [event(1, { type: "unexpected" })] },
    { ...valid, events: [event(1, { status: "unexpected" })] },
    { ...valid, events: [event(1, { time: "2026-02-30T00:00:00Z" })] },
    { ...valid, events: [event(1), event(3)] },
    { ...valid, events: [event(2), event(1)] },
    { ...valid, events: [event(1), event(2, { event_id: event(1).event_id })] },
    { ...valid, events: [], has_more: true },
    { ...valid, events: [...valid.events, event(3)] },
  ]) {
    const client = new Client(async () => reply(value));
    await assert.rejects(client.getRunEvents(runId, { limit: 2 }), {
      code: "invalid_response",
      outcome: "read_only",
    });
  }
  for (const wire of [
    JSON.stringify(valid).replace('"schema_version":1', '"schema_version":1.0'),
    JSON.stringify(valid).replace('"sequence":1', '"sequence":1.0'),
    JSON.stringify(valid).replace(
      '"schema_version":1',
      '"schema_version":1,"schema_version":1',
    ),
  ]) {
    const client = new Client(async () => simulationResponse(wire));
    await assert.rejects(client.getRunEvents(runId), { outcome: "read_only" });
  }
});

test("iterator rejects cross-page gaps, duplicate ids, cursor loops and identity changes", async () => {
  const first = page([event(1)], "next_1", true);
  const otherRelease = "rel_" + "d".repeat(24);
  for (const second of [
    page([event(3)], "next_3"),
    page([event(2, { event_id: event(1).event_id })], "next_2"),
    page([event(2)], "initial"),
    page([], "next_1"),
    page([event(2, { release_id: otherRelease })], "next_2", false, {
      release_id: otherRelease,
    }),
  ]) {
    const simulation = createSimulationTransport([
      read(base + "100&cursor=initial", first),
      read(base + "100&cursor=next_1", second),
    ]);
    const client = new Client(simulation.transport);
    const iterator = client.eventPages(runId, { cursor: "initial" });
    assert.deepEqual((await iterator.next()).value, first);
    await assert.rejects(iterator.next(), { outcome: "read_only" });
    simulation.assertComplete();
  }
});

test("cursor expiry and local cancellation do not perform fallback reads or writes", async () => {
  const calls = [];
  const client = new Client(async (path, options) => {
    calls.push([path, options.method]);
    return simulationResponse(
      '{"code":"cursor_expired","message":"untrusted"}',
      410,
    );
  });
  await assert.rejects(client.getRunEvents(runId, { cursor: "expired" }), {
    code: "cursor_expired",
    statusCode: 410,
    outcome: "read_only",
  });
  for (const options of [
    { cursor: "invalid&limit=2" },
    { cursor: "a".repeat(129) },
    { limit: 0 },
    { limit: 101 },
  ])
    await assert.rejects(client.getRunEvents(runId, options), {
      outcome: "not_sent",
    });
  await assert.rejects(client.eventPages(runId, { maxPages: 101 }).next(), {
    outcome: "not_sent",
  });
  await assert.rejects(
    client.getRunEvents(runId, { signal: AbortSignal.abort() }),
    StudioObservationAborted,
  );
  assert.deepEqual(calls, [[base + "100&cursor=expired", "GET"]]);
});

test("managed loopback allows only the generated GET event query", async () => {
  const urls = [];
  const transport = createLoopbackTransport("http://127.0.0.1:9123", {
    fetch: async (url) => {
      urls.push(url);
      return new Response(JSON.stringify(page([], "opaque")));
    },
  });
  const client = new Client(transport);
  await client.getRunEvents(runId, { cursor: "opaque", limit: 100 });
  const options = { method: "GET", headers: {}, redirect: "error" };
  for (const path of [
    base + "101",
    base + "1&cursor=a&unknown=b",
    base + "1&cursor=%2e",
    "/api/session?limit=1",
    base + "1\n",
  ])
    await assert.rejects(transport(path, options), { outcome: "not_sent" });
  await assert.rejects(transport(base + "1", { ...options, method: "POST" }), {
    outcome: "not_sent",
  });
  client.close();
  assert.deepEqual(urls, [
    "http://127.0.0.1:9123" + base + "100&cursor=opaque",
  ]);
});

test("local simulator exposes duplicates, reordering, and partial delivery", () => {
  const delivered = page([event(1), event(2), event(3)], "next");
  const sequence = (fault) =>
    [...simulateEventDelivery(delivered, { fault })].map(
      (item) => item.sequence,
    );
  assert.deepEqual(sequence("duplicate"), [1, 1, 2, 3]);
  assert.deepEqual(sequence("out_of_order"), [2, 1, 3]);
  const interrupted = simulateEventDelivery(delivered, { fault: "disconnect" });
  assert.equal(interrupted.next().value.sequence, 1);
  assert.throws(() => interrupted.next(), /disconnected/);
  assert.equal(delivered.next_cursor, "next");
});

test("instrumentation captures only safe metadata and hook failures leave work untouched", async () => {
  const events = [];
  const attempts = [];
  const secret = "synthetic-sensitive-marker";
  const run = {
    id: runId,
    ...identity,
    workflow_name: secret,
    version: 1,
    status: "running",
    inputs: { customer: secret },
    steps: [],
    receipts: {},
    result: null,
    reason: null,
    created_at: time,
    finished_at: null,
  };
  delete run.run_id;
  const client = new Client(
    async (path, options) => {
      attempts.push([path, options.method]);
      if (path === "/api/submissions") return reply(run);
      if (path.startsWith(base))
        return reply(page([event(1)], "private-cursor"));
      throw new Error(secret);
    },
    {
      instrumentation: (item) => {
        events.push(item);
        if (item.operation === "submit_run") throw new Error(secret);
        if (item.operation === "get_run_events")
          return Promise.reject(new Error(secret));
      },
    },
  );
  assert.equal(
    (await client.submitRun(releaseId, { customer: secret }, "replay-key")).id,
    runId,
  );
  await client.getRunEvents(runId, { cursor: "private-start" });
  await assert.rejects(client.getRun(runId), { code: "transport_error" });
  assert.equal(attempts.length, 3);
  assert.deepEqual(
    events.map(({ operation, status, runId, releaseId }) => [
      operation,
      status,
      runId,
      releaseId,
    ]),
    [
      ["submit_run", "running", runId, releaseId],
      ["get_run_events", "running", runId, releaseId],
      ["get_run", "error", runId, undefined],
    ],
  );
  assert.ok(
    events.every(
      (item) =>
        Number.isInteger(item.durationMs) &&
        item.durationMs >= 0 &&
        item.durationMs <= 300000,
    ),
  );
  const telemetry = JSON.stringify(events);
  for (const forbidden of [
    secret,
    "private-cursor",
    "private-start",
    "replay-key",
    releaseDigest,
    "transport_error",
  ])
    assert.ok(!telemetry.includes(forbidden));
});

test("OpenTelemetry adapter is lazy and filters IDs and extra attributes", async () => {
  const spans = [];
  const adapter = createOpenTelemetryInstrumentation({
    startSpan(name, options) {
      const span = { name, options };
      spans.push(span);
      return {
        end(time) {
          span.end = time;
        },
      };
    },
  });
  assert.deepEqual(spans, []);
  adapter({
    operation: "get_evidence",
    status: "ok",
    durationMs: 1,
    runId,
    releaseId,
    stepId: "unsafe data",
    input: "omitted",
  });
  adapter({ operation: "untrusted", status: "ok", durationMs: 1 });
  adapter({ operation: "get_run", status: "ok", durationMs: Infinity });
  assert.equal(spans.length, 1);
  assert.equal(spans[0].name, "workflow_studio.get_evidence");
  assert.deepEqual(spans[0].options.attributes, {
    "workflow_studio.status": "ok",
    "workflow_studio.duration_ms": 1,
    "workflow_studio.run_id": runId,
    "workflow_studio.release_id": releaseId,
  });
  assert.ok(spans[0].end >= spans[0].options.startTime);
});
