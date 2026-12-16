// Lane 7B2: the TypeScript client waits and repeats a write a standby refused.
import assert from "node:assert/strict";
import test from "node:test";
import { Client } from "./dist/index.js";

const releaseId = "rel_" + "c".repeat(24);
const inputs = { case_id: "CASE-1" };

test("a write refused by a standby is repeated after its retry time", async () => {
  const calls = [];
  const client = new Client(async (path, request) => {
    calls.push([path, request.method, request.body]);
    if (calls.length === 1)
      return {
        status: 503,
        json: async () => ({ code: "not_writer", message: "standby", retry_after_seconds: 1 }),
      };
    return { status: 403, json: async () => ({ code: "permission_denied" }) };
  });
  const started = Date.now();
  await assert.rejects(client.submitRun(releaseId, inputs, "synthetic-standby"), {
    statusCode: 403,
    code: "permission_denied",
  });
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1], calls[0]);
  assert.ok(Date.now() - started >= 900);
});

test("a not_writer refusal without a retry time is not repeated", async () => {
  let sent = 0;
  const client = new Client(async () => {
    sent += 1;
    return { status: 503, json: async () => ({ code: "not_writer" }) };
  });
  await assert.rejects(client.submitRun(releaseId, inputs, "synthetic-standby"), {
    statusCode: 503,
    code: "not_writer",
    outcome: "rejected",
  });
  assert.equal(sent, 1);
});
