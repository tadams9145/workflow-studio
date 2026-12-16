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

const project = fixture("certified_types_parity.json").project.files;
const example = JSON.parse(project["example-input.json"]);

test("the bound key lookup verifies the reported run against the frozen release", async () => {
  const source = project["release-contract.json"];
  const { release } = JSON.parse(source);
  const accepted = { state: "accepted", run_id: runId, status: "running" };
  const run = {
    id: runId, workflow_name: release.material.spec.name, version: release.version,
    release_id: release.id, release_digest: release.digest, status: "running", inputs: example,
    created_at: release.created_at, finished_at: null, steps: [], receipts: {}, result: null,
    reason: null,
  };
  const paths = [];
  const bound = bindWorkflow(new Client(async (path, request) => {
    assert.equal(request.method, "GET");
    paths.push(path);
    return { status: 200, json: async () => path.startsWith("/api/runs/") ? run : accepted };
  }), source);
  await assert.rejects(bound.getRequestStatus("short"), { code: "invalid_request" });
  assert.deepEqual(await bound.getRequestStatus(requestKey), accepted);
  assert.deepEqual(paths, [`/api/submissions/by-key/${requestKey}`, `/api/runs/${runId}`]);
  run.release_digest = "f".repeat(64);
  await assert.rejects(bound.getRequestStatus(requestKey), { code: "invalid_response" });
});

const decision = {
  packet_digest: "1".repeat(64), decision: "approve", reason: "Synthetic", idempotency_key: requestKey,
};
const reviewId = "rev_" + "a".repeat(24);
const financeOptions = { requestKey, expectedGeneration: 0 };

const keyedMethods = {
  "Client.run": (client, args) => client.run(releaseId, inputs, requestKey, ...args),
  "Client.decideReview": (client, args) => client.decideReview(reviewId, decision, ...args),
  "Client.financeRequest": (client, args) =>
    client.financeRequest("PUT", "/cases/ACR-1", { request_key: requestKey }, ...args),
  "BoundWorkflow.submit": (client, [options]) =>
    bindWorkflow(client, project["release-contract.json"]).submit(example, { requestKey, ...options }),
  "FinanceClient.updateCase": (client, [options]) =>
    new FinanceClient(client).updateCase("ACR-1", {}, { ...financeOptions, ...options }),
  "FinanceClient.consume": (client, [options]) =>
    new FinanceClient(client).consume(runId, { requestKey, ...options }),
  "FinanceClient.appendEvent": (client, [options]) =>
    new FinanceClient(client).appendEvent("ACR-1", {}, { requestKey, ...options }),
  "FinanceClient.assign": (client, [options]) =>
    new FinanceClient(client).assign("ACR-1", "synthetic", { ...financeOptions, ...options }),
};

for (const [name, send] of Object.entries(keyedMethods)) {
  for (const [mode, options, outcome] of [
    ["omitted", [], "rejected"],
    ["false", [{ recovery: false }], "rejected"],
    ["true", [{ recovery: true }], "unknown"],
  ]) {
    test(`${name} refusal with recovery ${mode}`, async () => {
      const expected = { statusCode: 403, code: "permission_denied", outcome };
      if (name !== "Client.financeRequest") expected.requestKey = requestKey;
      await assert.rejects(send(new Client(permissionDenied), options), expected);
    });
  }
}

for (const method of ["run", "submitRun"]) {
  test(`Client.${method} requires a key before sending a recovery`, async () => {
    let calls = 0;
    const client = new Client(async () => {
      calls += 1;
      return permissionDenied();
    });
    await assert.rejects(client[method](releaseId, inputs, undefined, { recovery: true }), {
      code: "invalid_request", outcome: "not_sent",
    });
    assert.equal(calls, 0);
  });
}

test("exported worker preserves a refused replay and consumes once", async () => {
  const directory = mkdtempSync(join(tmpdir(), "workflow-studio-recovery-"));
  let store;
  try {
    for (const [name, content] of Object.entries(project))
      writeFileSync(join(directory, name), content);
    mkdirSync(join(directory, "node_modules", "@workflow-studio"), { recursive: true });
    symlinkSync(fileURLToPath(new URL(".", import.meta.url)),
      join(directory, "node_modules", "@workflow-studio", "client"), "dir");
    const { execute } = await import(pathToFileURL(join(directory, "worker.mjs")));
    const { Store } = await import(pathToFileURL(join(directory, "store.mjs")));
    const submissions = [];
    let state = "lost";
    let approved = false;
    let recorded = false;
    const workflow = {
      validateInputs: (value) => value,
      async submit(value, { requestKey, recovery = false }) {
        submissions.push([value, requestKey, recovery]);
        if (state === "lost") throw new StudioRequestError("Fixture lost acknowledgement.");
        if (state === "refused")
          throw new StudioRequestError("Fixture refused replay.", 403, requestKey,
            "permission_denied", recovery ? "unknown" : "rejected");
        recorded = true;
        return { id: runId };
      },
      async getRequestStatus(key) {
        assert.equal(key, requestKey);
        return recorded ? { state: "accepted", run_id: runId } : { state: "unrecorded" };
      },
      reopen(id) {
        assert.equal(id, runId);
        return {
          inspect: async () => ({ id, inputs: example }),
          async observe() {
            return {
              state: approved ? "completed" : "awaiting_review", approved,
              fields: { result: "synthetic" }, run: { id, inputs: example },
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

test("reads scoped request status and gives up an unresolved key", async () => {
  const accepted = { state: "accepted", run_id: runId, status: "queued" };
  const client = new Client(async (path, request) => {
    if (path === "/api/session")
      return { status: 200, json: async () => ({ csrf: "synthetic" }) };
    if (path === `/api/submissions/by-key/${requestKey}` && request.method === "GET")
      return { status: 200, json: async () => accepted };
    assert.equal(path, "/api/submissions/by-key/give-up");
    assert.equal(request.method, "POST");
    assert.deepEqual(JSON.parse(request.body), { key: requestKey });
    return { status: 200, json: async () => ({ state: "abandoned" }) };
  });
  await client.connect();
  assert.deepEqual(await client.getRequestStatus(requestKey), accepted);
  assert.deepEqual(await client.giveUpRequest(requestKey), { state: "abandoned" });
});

test("activates, suspends and restores through the release routes", async () => {
  const states = { activate: "active", quarantine: "quarantined", restore: "published" };
  const client = new Client(async (path, request) => {
    if (path === "/api/session")
      return { status: 200, json: async () => ({ csrf: "synthetic" }) };
    assert.equal(request.method, "POST");
    assert.equal(path.slice(0, path.lastIndexOf("/")), `/api/releases/${releaseId}`);
    const status = states[path.split("/").at(-1)];
    assert.ok(status);
    return { status: 200, json: async () => ({
      status, release_digest: "1".repeat(64), authors: ["author"],
      publisher: "author", published_at: "2026-12-11T12:00:00Z",
      changed_by: "release-owner", changed_at: "2026-12-11T12:00:00Z",
    }) };
  });
  assert.equal((await client.activate(releaseId)).status, "active");
  assert.equal((await client.quarantine(releaseId)).status, "quarantined");
  assert.equal((await client.restore(releaseId)).status, "published");
});
