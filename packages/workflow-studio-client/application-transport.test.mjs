import assert from "node:assert/strict";
import { test } from "node:test";
import { Client, createApplicationTransport } from "./dist/index.js";

test("application requests are bearer-only and bound to a single secure origin", async () => {
  const requests = [];
  let tokenNumber = 0;
  const transport = createApplicationTransport("https://studio.example.invalid", {
    token: async () => `synthetic-${++tokenNumber}`,
    fetch: async (url, options) => {
      requests.push([url, options]);
      return Response.json({});
    },
  });
  const options = {
    method: "GET",
    redirect: "error",
    headers: {
      Cookie: "discarded",
      "X-Studio-CSRF": "discarded",
      Authorization: "discarded",
      "X-Forwarded-Host": "discarded",
    },
  };
  await assert.rejects(transport("/api/session", options));
  await assert.rejects(transport("/api/reviews/rev_test", options));
  const run = "/api/runs/run_" + "a".repeat(24);
  for (let index = 0; index < 2; index++) await transport(run, options);
  transport.close();

  assert.equal(requests.length, 2);
  for (const [index, [url, sent]] of requests.entries()) {
    assert.equal(url, "https://studio.example.invalid" + run);
    assert.equal(sent.headers.get("authorization"), `Bearer synthetic-${index + 1}`);
    assert.equal(sent.headers.has("cookie"), false);
    assert.equal(sent.headers.has("x-studio-csrf"), false);
    assert.equal(sent.headers.has("x-forwarded-host"), false);
    assert.equal(sent.redirect, "error");
    assert.equal(sent.credentials, "omit");
  }
});

test("application construction uses no session and defaults to HTTPS", () => {
  const options = { token: () => { throw new Error("No token expected"); } };
  assert.throws(() => Client.application("http://127.0.0.1:8817", options));
  assert.throws(() => Client.application("https://identity@studio.example.invalid", options));
  const client = Client.application("https://studio.example.invalid", options);
  assert.equal(client.usesApplicationIdentity, true);
  client.close();
});

const origin = "https://studio.example.invalid";
const run = "run_" + "a".repeat(24);
const release = "rel_" + "b".repeat(24);
const key = "generic-request";

test("an application recovers a lost generic write, resumes events and gives up a different key", async (t) => {
  const calls = [];
  const page = {
    schema_version: 1, run_id: run, release_id: release, release_digest: "c".repeat(64),
    events: [], has_more: false, next_cursor: "cursor_2",
  };
  const accepted = { state: "accepted", run_id: run, status: "queued" };
  const client = Client.application(origin, {
    token: () => "synthetic",
    async fetch(url, { method, body }) {
      calls.push([method, url.slice(origin.length), body && JSON.parse(body)]);
      if (calls.length === 1) throw new Error("Lost admission");
      return Response.json([accepted, page, { state: "abandoned" }][calls.length - 2]);
    },
  });
  t.after(() => client.close());
  await assert.rejects(client.submitRun(release, {}, key), { outcome: "unknown", requestKey: key });
  assert.deepEqual(await client.getRequestStatus(key), accepted);
  assert.deepEqual(await client.getRunEvents(run, { limit: 2, cursor: "cursor_2" }), page);
  assert.deepEqual(await client.giveUpRequest("another-key"), { state: "abandoned" });
  assert.deepEqual(calls, [
    ["POST", "/api/submissions", { release_id: release, inputs: {}, idempotency_key: key }],
    ["GET", "/api/submissions/by-key/" + key, undefined],
    ["GET", `/api/runs/${run}/events?limit=2&cursor=cursor_2`, undefined],
    ["POST", "/api/submissions/by-key/give-up", { key: "another-key" }],
  ]);
});

test("an application never supplies a bearer for other routes or malformed query strings", async (t) => {
  let tokens = 0;
  const transport = createApplicationTransport(origin, {
    token: () => { tokens++; return "synthetic"; },
    fetch: async () => Response.json({}),
  });
  t.after(() => transport.close());
  const base = "/api/pricing-review/v2/requests";
  const admission = base + "/adm-" + "1".repeat(32);
  const eligibility = `/api/releases/${release}/eligibility?workflow_id=pricing`;
  const events = `/api/runs/${run}/events?limit=1`;
  for (const [method, paths] of [
    ["GET", [
      base, base + "/by-key/.", base + "/by-key/..", base + "/by-key/%2e",
      base + "/by-key/~11", base + "/by-key/~3", base + "/by-key/%2E%2E",
      base + "/by-key/x%2Fy", base + "/by-key/key/give-up",
      admission + "/status\n", admission + "/packet", admission + "/result",
      admission + "/result?release_id=" + release + "&extra=1",
      admission + "/result?release_id=wrong", eligibility + "&workflow_id=other",
      eligibility + "/..", "/api/releases/" + release + "/contract",
      "/api/finance/cases/ACR-1/events?limit=1", "/api/submissions/by-key/short",
      "/api/submissions/by-key/" + key + "/extra", events + "01",
      events + "&cursor=a&limit=9", events + "&cursor=" + "x".repeat(129),
      "/api/pricing-review/v2/runs/pr2-" + "1".repeat(32) + "/packet",
    ]],
    ["POST", [admission + "/status", base + "/by-key/key", eligibility, events,
      base + "/by-key/./give-up", base + "/by-key/../give-up", base + "/by-key/~3/give-up",
      "/api/submissions/by-key/" + key, "/api/reviews", admission + "/decision"]],
    ["DELETE", [base, "/api/submissions"]],
  ]) {
    for (const path of paths)
      await assert.rejects(transport(path, { method, headers: {}, redirect: "error" }),
        { outcome: "not_sent" });
  }
  assert.equal(tokens, 0);
});

test("a token failure is unsent and a refusal after a lost reply remains unknown", async (t) => {
  let ready = false;
  let dispatched = 0;
  const client = Client.application(origin, {
    token: () => {
      if (!ready) throw new Error("Private provider detail");
      return "synthetic";
    },
    fetch: async () => {
      if (++dispatched === 1) throw new Error("Lost");
      return Response.json({ code: "application_workflow_denied" }, { status: 403 });
    },
  });
  t.after(() => client.close());
  await assert.rejects(client.submitRun(release, {}, key), { requestKey: key, outcome: "not_sent" });
  await assert.rejects(client.submitRun(release, {}, key, { recovery: true }),
    { requestKey: key, outcome: "unknown" });
  assert.equal(dispatched, 0);
  ready = true;
  await assert.rejects(client.submitRun(release, {}, key), { requestKey: key, outcome: "unknown" });
  await assert.rejects(client.submitRun(release, {}, key, { recovery: true }),
    { requestKey: key, code: "application_workflow_denied", outcome: "unknown" });
  await assert.rejects(client.submitRun(release, {}, "other-key"),
    { code: "application_workflow_denied", outcome: "rejected" });
});

test("release refusals disclose only a complete, well-formed replacement pair", async () => {
  let reply;
  const replacement = "rel_" + "e".repeat(24);
  const client = new Client(async () => new Response(reply, { status: 409 }));
  for (const code of ["release_inactive", "release_declined", "release_retired"]) {
    const body = { code, replacement_id: replacement, replacement_version: 4, message: "private" };
    reply = JSON.stringify(body);
    for (const recovery of [false, true]) {
      await assert.rejects(client.submitRun(release, {}, key, { recovery }), {
        code, outcome: recovery ? "unknown" : "rejected", requestKey: key,
        replacementId: replacement, replacementVersion: 4,
      });
    }
    for (reply of [
      ...[0, true, "4", null, 2 ** 53].map((replacement_version) =>
        JSON.stringify({ ...body, replacement_version })),
      ...["private", replacement + "\n", null].map((replacement_id) =>
        JSON.stringify({ ...body, replacement_id })),
      JSON.stringify(body).replace('"replacement_version":4', '"replacement_version":4.0'),
      JSON.stringify({ ...body, code: "request_key_reused" }),
    ]) {
      await assert.rejects(client.submitRun(release, {}, key), (error) => {
        assert.equal(error.replacementId, undefined);
        assert.equal(error.replacementVersion, undefined);
        assert.doesNotMatch(error.message, /private/);
        return true;
      });
    }
  }
});

test("a wrong-route pricing refusal on the shared submit endpoint is a definite first refusal", async () => {
  const client = new Client(async () => Response.json(
    { code: "pricing_v2_admission_only" }, { status: 409 },
  ));
  await assert.rejects(client.submitRun(release, {}, key),
    { requestKey: key, code: "pricing_v2_admission_only", outcome: "rejected" });
});

test("ambiguous key replies cannot be mistaken for an unused or abandoned key", async () => {
  const client = new Client(async () =>
    new Response('{"state":"accepted","state":"abandoned"}'));
  await assert.rejects(client.getRequestStatus(key),
    { code: "invalid_response", outcome: "read_only", requestKey: key });
  await assert.rejects(client.giveUpRequest(key),
    { code: "invalid_response", outcome: "unknown", requestKey: key });
});

test("conflicting refusal codes do not establish that an admission was rejected", async () => {
  const client = new Client(async () => new Response(
    '{"code":"service_unavailable","code":"pricing_v2_admission_only"}',
    { status: 409 },
  ));
  await assert.rejects(client.submitRun(release, {}, key),
    { code: "request_failed", outcome: "unknown", requestKey: key });
});

test("denying a give-up cannot rule out the original admission", async () => {
  const client = new Client(async () => Response.json(
    { code: "permission_denied" }, { status: 403 },
  ));
  await assert.rejects(client.giveUpRequest(key),
    { requestKey: key, code: "permission_denied", outcome: "unknown" });
});
