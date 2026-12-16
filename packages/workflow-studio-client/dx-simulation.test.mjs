import assert from "node:assert/strict";
import test from "node:test";
import {
  Client,
  createSimulationTransport,
  simulationResponse,
} from "./dist/index.js";

const release = "rel_" + "1".repeat(24);
const id = "run_" + "2".repeat(24);
const review = "rev_" + "3".repeat(24);
const requestKey = "fixture-request";
const digest = "4".repeat(64);
const created_at = "2026-11-12T00:00:00Z";
const queued = {
  id,
  workflow_name: "Synthetic",
  release_id: release,
  release_digest: digest,
  version: 1,
  status: "queued",
  inputs: {},
  steps: [],
  receipts: {},
  result: null,
  reason: null,
  created_at,
  finished_at: null,
  execution: {
    mode: "durable",
    attempt: 0,
    max_attempts: 3,
    next_node: "start",
    step_attempts: {},
    events: [],
  },
};

test("simulated pre-dispatch timeout never admits work", async () => {
  const simulation = createSimulationTransport([
    {
      method: "POST",
      path: "/api/submissions",
      fault: "before_dispatch_timeout",
    },
  ]);
  const client = new Client(simulation.transport);
  await assert.rejects(client.submitRun(release, {}, requestKey), {
    outcome: "not_sent",
    requestKey,
  });
  assert.deepEqual(simulation.stats(), {
    attempted: 1,
    dispatched: 0,
    remaining: 0,
  });
  simulation.assertComplete();
});

for (const fault of ["after_dispatch_timeout", "malformed_acknowledgement"]) {
  test(`simulated ${fault} leaves a readable admitted run and requires explicit replay`, async () => {
    let admission = null;
    const simulation = createSimulationTransport([
      {
        method: "POST",
        path: "/api/submissions",
        fault,
        response: (options) => {
          const request = JSON.parse(options.body);
          assert.deepEqual(request, {
            release_id: release,
            inputs: {},
            idempotency_key: requestKey,
          });
          admission = queued;
          return simulationResponse(JSON.stringify(queued), 202);
        },
      },
      { method: "GET", path: `/api/runs/${id}`, fault: "disconnect" },
      {
        method: "GET",
        path: `/api/runs/${id}`,
        response: () => simulationResponse(JSON.stringify(admission)),
      },
      {
        method: "POST",
        path: "/api/submissions",
        response: (options) => {
          assert.equal(JSON.parse(options.body).idempotency_key, requestKey);
          return simulationResponse(JSON.stringify(admission), 202);
        },
      },
    ]);
    const client = new Client(simulation.transport);
    await assert.rejects(client.submitRun(release, {}, requestKey), {
      outcome: "unknown",
      requestKey,
    });
    assert.equal(simulation.stats().dispatched, 1);
    await assert.rejects(client.getRun(id), {
      code: "transport_error",
      outcome: "read_only",
    });
    assert.equal((await client.getRun(id)).id, id);
    assert.equal((await client.submitRun(release, {}, requestKey)).id, id);
    assert.deepEqual(simulation.stats(), {
      attempted: 4,
      dispatched: 3,
      remaining: 0,
    });
    simulation.assertComplete();
  });
}

test("simulated expired review and unavailable operation return bounded rejection codes", async () => {
  const simulation = createSimulationTransport([
    {
      method: "POST",
      path: `/api/reviews/${review}/decisions`,
      fault: "review_expired",
    },
    {
      method: "POST",
      path: "/api/submissions",
      fault: "operation_unavailable",
    },
  ]);
  const client = new Client(simulation.transport);
  await assert.rejects(
    client.decideReview(review, {
      packet_digest: digest,
      decision: "approve",
      reason: "Synthetic",
      idempotency_key: requestKey,
    }),
    { code: "review_expired", outcome: "rejected", requestKey },
  );
  await assert.rejects(client.submitRun(release, {}, requestKey), {
    code: "release_unavailable",
    outcome: "rejected",
    requestKey,
  });
  simulation.assertComplete();
});
