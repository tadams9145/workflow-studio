import assert from "node:assert/strict";
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { bindWorkflow, Client, StudioRequestError } from "./dist/index.js";
import { FinanceClient } from "./dist/finance.js";

function fixture(name) {
  const staged = new URL(name, import.meta.url);
  const inRepo = new URL(`../../studio_tests/fixtures/${name}`, import.meta.url);
  return JSON.parse(readFileSync(existsSync(staged) ? staged : inRepo, "utf8"));
}

const releaseId = "rel_" + "c".repeat(24);
const runId = "run_" + "a".repeat(24);
const requestKey = "synthetic-recovery";
const inputs = { case_id: "CASE-1" };
const permissionDenied = async () => ({
  status: 403,
  json: async () => ({ code: "permission_denied" }),
});
const unknownRefusal = { code: "permission_denied", outcome: "unknown", requestKey };

for (const row of fixture("recovery_outcomes.json")) {
  test(`first send and recovery of ${row.response}`, async () => {
    const calls = [];
    const client = new Client(async (path, request) => {
      calls.push([path, request]);
      return {
        status: row.status,
        json: async () => {
          if (row.response === "unreadable") throw new Error("Unreadable response");
          return { code: row.response, message: "Fixture refusal" };
        },
      };
    });
    const messages = [];
    for (const [options, expected] of [
      [[], row.first], [[{ recovery: false }], row.first], [[{ recovery: true }], row.recovery],
    ]) {
      await assert.rejects(client.submitRun(releaseId, inputs, requestKey, ...options), (error) => {
        assert.ok(error instanceof StudioRequestError);
        assert.deepEqual(
          [error.statusCode, error.code, error.outcome, error.requestKey],
          [row.status, row.code, expected, requestKey],
        );
        messages.push(error.message);
        return true;
      });
    }
    assert.deepEqual(messages, Array(3).fill(messages[0]));
    assert.equal(calls.length, 3);
    assert.equal(calls[0][0], "/api/submissions");
    assert.deepEqual(calls, Array(3).fill(calls[0]));
  });
}

for (const [code, { statuses, outcome }] of Object.entries(fixture("refusal_outcomes.json"))) {
  for (const status of statuses) {
    test(`first submission keeps frozen refusal ${status} ${code}`, async () => {
      const client = new Client(async () => ({ status, json: async () => ({ code }) }));
      const expected = { statusCode: status, code, outcome };
      await assert.rejects(client.submitRun(releaseId, inputs, requestKey), expected);
      await assert.rejects(
        client.submitRun(releaseId, inputs, requestKey, { recovery: false }), expected,
      );
    });
  }
}

test("recovery keeps a successful admission", async () => {
  const run = {
    id: runId,
    workflow_name: "Fixture",
    release_id: releaseId,
    release_digest: "1".repeat(64),
    version: 1,
    inputs,
    status: "queued",
    steps: [],
    receipts: {},
    result: null,
    reason: null,
    created_at: "2026-01-01T00:00:00Z",
    finished_at: null,
    execution: {
      mode: "durable", attempt: 0, max_attempts: 3, next_node: null, events: [], step_attempts: {},
    },
  };
  const client = new Client(async () => ({ status: 202, json: async () => run }));
  assert.deepEqual(
    await client.submitRun(releaseId, inputs, requestKey, { recovery: true }),
    await client.submitRun(releaseId, inputs, requestKey),
  );
});

test("inline run and review decision propagate recovery", async () => {
  const client = new Client(permissionDenied);
  await assert.rejects(client.run(releaseId, inputs, requestKey, { recovery: true }), unknownRefusal);
  const request = {
    packet_digest: "1".repeat(64), decision: "approve", reason: "Synthetic", idempotency_key: requestKey,
  };
  await assert.rejects(
    client.decideReview("rev_" + "a".repeat(24), request, { recovery: true }), unknownRefusal,
  );
});

const project = fixture("certified_types_parity.json").project.files;
const example = JSON.parse(project["example-input.json"]);

test("bound workflow propagates recovery", async () => {
  const workflow = bindWorkflow(new Client(permissionDenied), project["release-contract.json"]);
  await assert.rejects(workflow.submit(example, { requestKey, recovery: true }), unknownRefusal);
});

test("Finance keyed mutations propagate recovery", async () => {
  const finance = new FinanceClient(new Client(permissionDenied));
  const options = { requestKey, recovery: true, expectedGeneration: 0 };
  await assert.rejects(finance.updateCase("ACR-1", {}, options), unknownRefusal);
  await assert.rejects(finance.consume(runId, options), unknownRefusal);
  await assert.rejects(finance.appendEvent("ACR-1", {}, options), unknownRefusal);
  await assert.rejects(finance.assign("ACR-1", "synthetic", options), unknownRefusal);
});

test("Finance namespace transport supports a keyed recovery", async () => {
  const client = new Client(permissionDenied);
  await assert.rejects(
    client.financeRequest("PUT", "/cases/ACR-1", { request_key: requestKey }, { recovery: true }),
    { statusCode: 403, code: "permission_denied", outcome: "unknown" },
  );
});

test("exported worker preserves a refused replay and consumes once", async () => {
  const directory = mkdtempSync(join(tmpdir(), "eva-recovery-"));
  let store;
  try {
    for (const [name, content] of Object.entries(project))
      writeFileSync(join(directory, name), content);
    mkdirSync(join(directory, "node_modules", "@eva"), { recursive: true });
    symlinkSync(fileURLToPath(new URL(".", import.meta.url)),
      join(directory, "node_modules", "@eva", "workflow-client"), "dir");
    const { execute } = await import(pathToFileURL(join(directory, "worker.mjs")));
    const { Store } = await import(pathToFileURL(join(directory, "store.mjs")));
    const submissions = [];
    let state = "lost";
    let approved = false;
    const workflow = {
      validateInputs: (value) => value,
      async submit(value, { requestKey, recovery = false }) {
        submissions.push([value, requestKey, recovery]);
        if (state === "lost") throw new StudioRequestError("Fixture lost acknowledgement.");
        if (state === "refused")
          throw new StudioRequestError("Fixture refused replay.", 403, requestKey,
            "permission_denied", recovery ? "unknown" : "rejected");
        return { id: runId };
      },
      reopen(id) {
        assert.equal(id, runId);
        return {
          async observe() {
            return {
              state: approved ? "completed" : "awaiting_review", approved,
              fields: { result: "synthetic" }, run: {},
            };
          },
        };
      },
    };
    const path = join(directory, "worker.sqlite");
    store = new Store(path);
    const executeAction = (action, value) => execute(workflow, store, action, requestKey, value);
    assert.deepEqual(await executeAction("submit", example), {
      state: "unknown", request_key: requestKey,
    });
    store.close();
    store = undefined;
    store = new Store(path);
    state = "refused";
    const result = await executeAction("replay");
    assert.equal(result.state, "unknown");
    assert.equal(result.request_key, requestKey);
    assert.equal(result.effect_recorded, false);
    assert.match(result.message, /replay/);
    assert.equal(store.read(requestKey).run_id, null);
    assert.deepEqual(JSON.parse(store.read(requestKey).inputs), example);
    assert.equal(store.db.prepare("SELECT COUNT(*) AS count FROM intents").get().count, 1);
    assert.equal(store.db.prepare("SELECT COUNT(*) AS count FROM effects").get().count, 0);
    assert.equal((await executeAction("submit", example)).state, "unknown");

    state = "ready";
    assert.equal((await executeAction("replay")).run_id, runId);
    assert.equal((await executeAction("consume")).effect_recorded, false);
    approved = true;
    assert.equal((await executeAction("consume")).effect_recorded, true);
    assert.equal((await executeAction("consume")).effect_recorded, false);
    assert.equal((await executeAction("replay")).effect_recorded, false);
    assert.equal((await executeAction("submit", example)).effect_recorded, false);
    assert.deepEqual(submissions, [
      [example, requestKey, false], [example, requestKey, true], [example, requestKey, true],
    ]);
    assert.equal(store.db.prepare("SELECT COUNT(*) AS count FROM effects").get().count, 1);
  } finally {
    store?.close();
    rmSync(directory, { recursive: true, force: true });
  }
});
