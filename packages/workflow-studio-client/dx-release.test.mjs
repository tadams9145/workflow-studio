import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import {
  bindWorkflow,
  Client,
  parseReleaseContract,
  StudioObservationAborted,
  StudioWaitTimeout,
} from "./dist/index.js";
import { canonicalJson, parseWireJson } from "./dist/canonical.js";

const rel = "rel_" + "1".repeat(24);
const runId = "run_" + "2".repeat(24);
const resultId = "rcp_" + "3".repeat(24);
const reviewId = "rev_" + "4".repeat(24);
const reviewReceiptId = "rcp_" + "5".repeat(24);
const stamp = "2026-11-12T00:00:00+00:00";
const key = "submit-fixture-01";

function schema(type, options = {}) {
  return {
    type,
    nullable: false,
    enum: [],
    format: null,
    properties: [],
    items: null,
    max_items: 50,
    ...options,
  };
}
function field(name, type, options = {}) {
  return { ...schema(type), name, required: true, ...options };
}
const profile = field("profile", "object", {
  properties: [
    field("date", "string", { format: "date" }),
    field("amount", "string", { format: "decimal", nullable: true }),
    field("counts", "array", {
      required: false,
      max_items: 2,
      items: schema("integer"),
    }),
  ],
});
const inputs = {
  route: "fast",
  profile: {
    date: "2024-02-29",
    amount: "123456789012345678.123456",
    counts: [1, 2],
  },
};
const node = (id, kind, bindings, options = {}) => ({
  id,
  kind,
  bindings,
  label: id,
  operation: null,
  equals: null,
  position: { x: 0, y: 0 },
  ...options,
});
const from = (field, path = [], source = "input") => ({ field, path, source });
const edge = (source, target, port) => ({ source, target, port });
function hash(value) {
  return createHash("sha256").update(canonicalJson(value)).digest("hex");
}
function makeRelease(review = false, mutate = () => {}) {
  const material = {
    team: "demo",
    operations: {},
    spec: {
      id: "example",
      name: "Example",
      schema_version: review ? 3 : 2,
      description: "",
      inputs: [field("route", "string", { enum: ["fast", "slow"] }), profile],
      example_input: inputs,
      nodes: review
        ? [
            node(
              "confirm",
              "review",
              { date: from("profile", ["date"]) },
              {
                review: {
                  expires_after_seconds: 3600,
                  evidence_max_age_seconds: 3600,
                },
              },
            ),
            node("publish", "publish", { date: from("profile", ["date"]) }),
          ]
        : [
            node(
              "choice",
              "condition",
              { value: from("route") },
              { equals: "fast" },
            ),
            node("fast", "publish", { date: from("profile", ["date"]) }),
            node("slow", "publish", { details: from("profile") }),
          ],
      edges: review
        ? [edge("confirm", "publish", "approved")]
        : [edge("choice", "fast", "yes"), edge("choice", "slow", "no")],
    },
  };
  mutate(material);
  const materialWire = JSON.stringify(material).replaceAll(
    '"position":{"x":0,"y":0}',
    '"position":{"x":0.0,"y":0.0}',
  );
  const digest = hash(parseWireJson(materialWire));
  const wire = `{"schema_version":1,"release":{"id":"${rel}","workflow_id":"example","version":1,"digest":"${digest}","created_at":"${stamp}","material":${materialWire}}}`;
  return { wire, digest };
}
function snapshot(digest, overrides = {}) {
  return {
    id: runId,
    release_id: rel,
    release_digest: digest,
    version: 1,
    workflow_name: "Example",
    status: "running",
    inputs,
    created_at: stamp,
    finished_at: null,
    reason: null,
    steps: [],
    receipts: {},
    result: null,
    ...overrides,
  };
}
function completed(digest, nodeId, fields, overrides = {}) {
  return snapshot(digest, {
    status: "completed",
    finished_at: stamp,
    receipts: { [nodeId]: resultId },
    steps: [
      {
        sequence: 1,
        node_id: nodeId,
        label: nodeId,
        status: "completed",
        time: stamp,
        receipt_id: resultId,
      },
    ],
    result: {
      fields,
      origins: Object.fromEntries(
        Object.keys(fields).map((name) => [name, "caller"]),
      ),
      review: "pending",
      receipt_id: resultId,
    },
    ...overrides,
  });
}
function response(value) {
  const wire = typeof value === "string" ? value : JSON.stringify(value);
  return {
    status: 200,
    text: async () => wire,
    json: async () => JSON.parse(wire),
  };
}
function fixture(responder) {
  const calls = [];
  return {
    calls,
    client: new Client(async (path, options) => {
      calls.push({
        path,
        method: options.method,
        body: options.body && JSON.parse(options.body),
      });
      return response(await responder(path, options));
    }),
  };
}

test("fetches and verifies a closed release envelope including integral float tokens", async () => {
  const { wire, digest } = makeRelease();
  const { client, calls } = fixture(() => wire);
  const contract = await client.getReleaseContract(rel);
  assert.equal(contract.release.digest, digest);
  assert.ok(Object.isFrozen(contract.release.material.spec.inputs[0]));
  assert.deepEqual(calls, [
    { path: `/api/releases/${rel}/contract`, method: "GET", body: undefined },
  ]);
  assert.equal(
    bindWorkflow(client, contract).validateInputs(inputs).profile.date,
    "2024-02-29",
  );
  for (const invalid of [
    wire.replace('"schema_version":1', '"schema_version":1.0'),
    wire.replace('"schema_version":1', '"schema_version":2'),
    wire.replace(
      '"schema_version":1',
      '"schema_version":1,"schema_versio\\u006e":1',
    ),
    wire.replace('"release":', '"extra":null,"release":'),
    wire.replace('"x":0.0', '"x":0'),
    wire.replace('"date","format":"date"', '"date","format":"invalid"'),
    wire.replace(digest, "f".repeat(64)),
    " ".repeat(5 * 1024 * 1024) + wire,
  ].filter((invalid) => invalid !== wire)) {
    await assert.rejects(parseReleaseContract(invalid), {
      outcome: "read_only",
    });
  }
  const otherRelease = fixture(() =>
    wire.replace(rel, "rel_" + "a".repeat(24)),
  );
  await assert.rejects(otherRelease.client.getReleaseContract(rel), {
    outcome: "read_only",
  });
});

test("checkRelease reports the exact pin's eligibility without updating the lock", async () => {
  const { wire, digest } = makeRelease();
  const active = {
    release_id: rel, workflow_id: "example", release_digest: digest,
    eligible: true, reason: "active", replacement_id: null, replacement_version: null,
  };
  const suspended = {
    ...active, eligible: false, reason: "suspended",
    replacement_id: "rel_" + "a".repeat(24), replacement_version: 2,
  };
  const retired = { ...active, eligible: false, reason: "retired" };
  let answer = active;
  const { client, calls } = fixture(() => answer);
  const bound = bindWorkflow(client, wire);
  assert.equal(calls.length, 0);
  for (answer of [
    active,
    suspended,
    retired,
    { ...suspended, reason: "published" },
    { ...retired, reason: "declined" },
    { ...retired, reason: "pricing_source_unavailable" },
    active,
  ]) {
    assert.deepEqual(await bound.checkRelease(), answer);
    assert.deepEqual(calls.at(-1), {
      path: `/api/releases/${rel}/eligibility?workflow_id=example`, method: "GET", body: undefined,
    });
  }
  for (answer of [
    { ...active, release_digest: "c".repeat(64) }, { ...active, workflow_id: "other" },
    { ...active, release_id: suspended.replacement_id }, { ...active, eligible: 1 },
    { ...active, reason: "retired" }, { ...active, unexpected: true },
    { ...retired, reason: "active" }, { ...suspended, reason: "pricing_source_unavailable" },
    ...["release_inactive", "release_declined", "release_retired", "quarantined"].map(
      (reason) => ({ ...retired, reason }),
    ),
    { ...retired, replacement_version: 1 }, { ...suspended, replacement_id: rel },
    { ...suspended, replacement_version: 1 },
    { ...suspended, replacement_version: 0 }, { ...suspended, replacement_id: "invalid" },
    JSON.stringify(suspended).replace('"replacement_version":2', '"replacement_version":2.0'),
  ]) await assert.rejects(bound.checkRelease(), { outcome: "read_only" });
  const count = calls.length;
  const invalid = bindWorkflow(client, wire.replace(digest, "d".repeat(64)));
  await assert.rejects(invalid.checkRelease(), { outcome: "read_only" });
  await assert.rejects(invalid.giveUpRequest(key), { outcome: "not_sent" });
  assert.equal(calls.length, count);
});

test("validates nested optional, nullable, enum, date, decimal, exact keys and bounds before dispatch", async () => {
  const { wire } = makeRelease();
  const { client, calls } = fixture(() => assert.fail("unexpected request"));
  const bound = bindWorkflow(client, wire);
  assert.deepEqual(
    bound.validateInputs({
      ...inputs,
      profile: { date: "0001-01-01", amount: null },
    }),
    { ...inputs, profile: { date: "0001-01-01", amount: null } },
  );
  for (const [bad, field] of [
    [
      { ...inputs, profile: { ...inputs.profile, date: "2025-02-29" } },
      "profile",
    ],
    [
      { ...inputs, profile: { ...inputs.profile, date: "0000-01-01" } },
      "profile",
    ],
    [
      { ...inputs, profile: { ...inputs.profile, date: "2024-02-29\n" } },
      "profile",
    ],
    [{ ...inputs, profile: { ...inputs.profile, amount: 1.23 } }, "profile"],
    [{ ...inputs, profile: { ...inputs.profile, amount: "00.12" } }, "profile"],
    [
      { ...inputs, profile: { ...inputs.profile, amount: "1.2345678" } },
      "profile",
    ],
    [
      { ...inputs, profile: { ...inputs.profile, counts: [1, 2, 3] } },
      "profile",
    ],
    [{ ...inputs, profile: { ...inputs.profile, counts: [1.5] } }, "profile"],
    [{ ...inputs, profile: { date: "2024-01-01" } }, "profile"],
    [{ ...inputs, profile: { ...inputs.profile, extra: null } }, "profile"],
    [{ ...inputs, route: "other" }, "route"],
    [{ ...inputs, extra: null }, undefined],
  ]) {
    await assert.rejects(
      bound.submit(bad, { requestKey: key }),
      (error) => error.outcome === "not_sent" && error.field === field,
    );
  }
  const big = makeRelease(false, (material) => {
    material.spec.inputs = [
      ...material.spec.inputs,
      field("memo", "array", {
        required: false,
        items: schema("string"),
      }),
    ];
  });
  const withMemo = bindWorkflow(client, big.wire);
  await assert.rejects(
    withMemo.submit(
      { ...inputs, memo: ["é".repeat(2000), "é".repeat(2000)] },
      { requestKey: key },
    ),
    { outcome: "not_sent" },
  );
  await assert.rejects(
    withMemo.submit(
      { ...inputs, memo: ["a".repeat(2001)] },
      { requestKey: key },
    ),
    { outcome: "not_sent", field: "memo" },
  );
  assert.equal(calls.length, 0);
});

test("rejects parsed decimal and exponent tokens for integer inputs before dispatch", async () => {
  const { wire } = makeRelease(false, (material) => {
    material.spec.inputs.push(field("revision", "integer"));
    material.spec.inputs[1] = {
      ...profile,
      properties: [...profile.properties, field("revision", "integer")],
    };
    material.spec.example_input = {
      ...inputs,
      revision: 3,
      profile: { ...inputs.profile, revision: 3 },
    };
  });
  const { client, calls } = fixture(() => assert.fail("unexpected request"));
  const bound = bindWorkflow(client, wire);
  const valid = {
    revision: 3,
    ...inputs,
    profile: { ...inputs.profile, revision: 3 },
  };
  assert.deepEqual(bound.validateInputs(valid), valid);
  const validWire = JSON.stringify(valid);
  for (const token of ["3.0", "3e0"]) {
    for (const [badWire, field] of [
      [validWire.replace('"revision":3', `"revision":${token}`), "revision"],
      [validWire.replace('"revision":3}}', `"revision":${token}}}`), "profile"],
      [validWire.replace('"counts":[1,2]', `"counts":[1,${token}]`), "profile"],
    ]) {
      const bad = parseWireJson(badWire);
      const expected = { code: "invalid_inputs", outcome: "not_sent", field };
      assert.throws(() => bound.validateInputs(bad), expected);
      await assert.rejects(bound.submit(bad, { requestKey: key }), {
        ...expected,
        requestKey: key,
      });
    }
  }
  assert.equal(calls.length, 0);
});

test("preserves parsed number tokens through validation, snapshotting and dispatch", async () => {
  const { wire, digest } = makeRelease(false, (material) => {
    material.spec.inputs[1] = {
      ...profile,
      properties: [
        ...profile.properties,
        field("measurement", "number", { required: false }),
        field("samples", "array", { required: false, items: schema("number") }),
      ],
    };
  });
  const inputWire = JSON.stringify(inputs).replace(
    '"counts":[1,2]',
    '"counts":[1,2],"measurement":3e0,"samples":[3.0,3,0.0,-0.0]',
  );
  const parsed = parseWireJson(inputWire);
  const responseWire = JSON.stringify(snapshot(digest)).replace(
    `"inputs":${JSON.stringify(inputs)}`,
    `"inputs":${inputWire}`,
  );
  let sentBody;
  const { client } = fixture((_path, { body }) => {
    sentBody = body;
    return responseWire;
  });
  const bound = bindWorkflow(client, wire);
  const validated = bound.validateInputs(parsed);
  parsed.profile.measurement = 7;
  parsed.profile.samples[0] = 8;
  assert.equal(validated.profile.measurement, 3);
  assert.equal(validated.profile.samples[0], 3);
  const pending = bound.submit(validated, { requestKey: key });
  validated.profile.samples[1] = 9;
  assert.equal((await pending).id, runId);
  assert.match(sentBody, /"measurement":3\.0/);
  assert.match(sentBody, /"samples":\[3\.0,3,0\.0,-0\.0\]/);
});

test("rejects caller serialization hooks and accessors before taking a snapshot", async () => {
  const { wire } = makeRelease();
  const { client, calls } = fixture(() => assert.fail("unexpected request"));
  const bound = bindWorkflow(client, wire);
  let invoked = 0;
  const hook = () => {
    invoked++;
    return null;
  };
  const withGetter = {
    ...inputs,
    profile: {
      ...inputs.profile,
      get date() {
        return hook();
      },
    },
  };
  const withHook = { ...inputs, profile: { ...inputs.profile } };
  Object.defineProperty(withHook.profile, "toJSON", { value: hook });
  for (const bad of [withGetter, withHook]) {
    assert.throws(() => bound.validateInputs(bad), {
      code: "invalid_inputs",
      outcome: "not_sent",
    });
    await assert.rejects(bound.submit(bad, { requestKey: key }), {
      code: "invalid_inputs",
      outcome: "not_sent",
    });
  }
  assert.equal(invoked, 0);
  assert.equal(calls.length, 0);
});

test("snapshots mutable inputs, retains ambiguous keys, and reopens without writing", async () => {
  const { wire, digest } = makeRelease();
  const { client, calls } = fixture((path) =>
    path === "/api/submissions"
      ? snapshot(digest)
      : completed(digest, "fast", { date: inputs.profile.date }),
  );
  const bound = bindWorkflow(client, wire);
  const input = structuredClone(inputs);
  const options = { requestKey: key };
  const pending = bound.submit(input, options);
  input.profile.date = "2025-01-01";
  options.requestKey = "different-key";
  assert.equal((await pending).id, runId);
  assert.deepEqual(calls[0].body, {
    inputs,
    release_id: rel,
    idempotency_key: key,
  });
  const handle = bound.reopen(runId);
  const outcome = await handle.observe();
  assert.equal(outcome.state, "completed");
  assert.equal(outcome.approved, false);
  assert.deepEqual(outcome.fields, { date: inputs.profile.date });
  assert.equal(calls.filter(({ method }) => method === "POST").length, 1);

  const wrong = fixture(() =>
    snapshot(digest, { release_digest: "a".repeat(64) }),
  );
  await assert.rejects(
    bindWorkflow(wrong.client, wire).submit(inputs, { requestKey: key }),
    { outcome: "unknown", requestKey: key },
  );
  await assert.rejects(
    bindWorkflow(wrong.client, wire).reopen(runId).inspect(),
    { outcome: "read_only" },
  );
  const lost = fixture(() => {
    throw new Error("lost transport");
  });
  await assert.rejects(
    bindWorkflow(lost.client, wire).submit(inputs, { requestKey: key }),
    { outcome: "unknown", requestKey: key, code: "transport_error" },
  );
  assert.equal(lost.calls.length, 1);
});

test("selects exactly the publish branch associated with the snapshot receipt", async () => {
  const { wire, digest } = makeRelease();
  const slowInputs = { ...inputs, route: "slow" };
  const valid = completed(
    digest,
    "slow",
    { details: inputs.profile },
    { inputs: slowInputs },
  );
  let current = valid;
  const { client } = fixture(() => current);
  const handle = bindWorkflow(client, wire).reopen(runId);
  assert.equal(
    (await handle.observe()).fields.details.date,
    inputs.profile.date,
  );
  for (const invalid of [
    completed(
      digest,
      "slow",
      { date: inputs.profile.date },
      { inputs: slowInputs },
    ),
    completed(digest, "fast", {
      date: inputs.profile.date,
      details: inputs.profile,
    }),
    { ...valid, version: 2 },
    { ...valid, receipts: { ...valid.receipts, fast: resultId } },
    { ...valid, steps: [] },
    JSON.stringify(valid).replaceAll('"counts":[1,2]', '"counts":[1.0,2]'),
  ]) {
    current = invalid;
    await assert.rejects(handle.inspect(), { outcome: "read_only" });
  }
});

test("settled approval requires the approved packet for the pinned review and exact output", async () => {
  const { wire, digest } = makeRelease(true);
  const fields = { date: inputs.profile.date };
  const origins = { date: "caller" };
  const packet = {
    schema_version: 1,
    id: reviewId,
    run_id: runId,
    workflow_id: "example",
    release_id: rel,
    release_digest: digest,
    node_id: "confirm",
    submitter: "author",
    fields,
    origins,
    receipt_digests: {},
    created_at: stamp,
    expires_at: "2026-11-12T01:00:00Z",
    evidence_max_age_seconds: 3600,
  };
  const makeReview = (packet) => {
    const packet_digest = hash(packet);
    return {
      packet,
      packet_digest,
      status: "approved",
      decision: {
        id: "dec_" + "6".repeat(24),
        reviewer: "reviewer",
        role: "reviewer",
        decision: "approve",
        reason: "Verified fixture.",
        idempotency_key: "review-key",
        packet_digest,
        decided_at: "2026-11-12T00:01:00Z",
      },
    };
  };
  let saved = makeReview(packet);
  function withApproval() {
    const run = completed(digest, "publish", fields, {
      approval: {
        review_id: reviewId,
        status: "approved",
        packet_digest: saved.packet_digest,
      },
      receipts: { confirm: reviewReceiptId, publish: resultId },
    });
    run.result.review = "approved";
    return run;
  }
  let current = withApproval();
  const { client } = fixture((path) =>
    path.includes("/reviews/") ? saved : current,
  );
  const handle = bindWorkflow(client, wire).reopen(runId);
  assert.equal((await handle.observe()).approved, true);

  saved = makeReview({ ...packet, fields: { date: "2025-01-01" } });
  current = withApproval();
  await assert.rejects(handle.inspect(), { outcome: "read_only" });
  current = completed(digest, "publish", fields);
  await assert.rejects(handle.observe(), { outcome: "read_only" });
  current = snapshot(digest, {
    status: "awaiting_review",
    approval: {
      review_id: reviewId,
      status: "pending",
      packet_digest: saved.packet_digest,
    },
    execution: {
      mode: "durable",
      attempt: 1,
      max_attempts: 3,
      next_node: "confirm",
      step_attempts: {},
      events: [],
    },
  });
  assert.deepEqual(await handle.observe(), {
    state: "awaiting_review",
    run: current,
    approved: false,
  });
});

test("observes cancellation and poll limits locally and traces the pinned result", async () => {
  const { wire, digest } = makeRelease();
  const fields = { date: inputs.profile.date };
  let current = snapshot(digest);
  let receiptDigest = digest;
  const { client, calls } = fixture((path) =>
    path.includes("/evidence/")
      ? {
          id: resultId,
          node_id: "fast",
          run_id: runId,
          invocation_id: "inv_fixture",
          operation_id: "publish",
          origin: "saved_result",
          release_digest: receiptDigest,
          content_digest: hash(fields),
          request_digest: hash(fields),
          captured_at: stamp,
          integrity: "verified",
          payload: fields,
          lineage: {
            date: {
              receipt_id: null,
              source: "input",
              field: "profile",
              path: ["date"],
              origin: "caller",
              value_digest: hash(fields.date),
            },
          },
        }
      : current,
  );
  const handle = bindWorkflow(client, wire).reopen(runId);
  await assert.rejects(handle.observe({ maxPolls: 1 }), StudioWaitTimeout);
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(
    handle.observe({ signal: controller.signal }),
    StudioObservationAborted,
  );
  current = completed(digest, "fast", fields);
  assert.deepEqual(
    (await handle.trace()).receipts.map((receipt) => receipt.id),
    [resultId],
  );
  receiptDigest = "b".repeat(64);
  await assert.rejects(handle.trace(), { outcome: "read_only" });
  assert.ok(calls.every(({ method }) => method === "GET"));
});

test("resolves nested output fields from immutable operation definitions", async () => {
  const withOperation = makeRelease(false, (material) => {
    material.operations["pinned.v1"] = {
      id: "pinned.v1",
      label: "Pinned",
      description: "",
      schema_version: 2,
      connection: "synthetic-fixture",
      inputs: [],
      outputs: [profile],
      example_input: {},
      fixture_response: { profile: inputs.profile },
      fixture_cases: [],
    };
    material.spec.nodes.unshift(
      node("lookup", "operation", {}, { operation: "pinned.v1" }),
    );
    material.spec.edges.push(edge("lookup", "choice", "next"));
    material.spec.nodes.find(({ id }) => id === "fast").bindings.date = from(
      "profile",
      ["date"],
      "lookup",
    );
  });
  const fields = { date: inputs.profile.date };
  let current = completed(withOperation.digest, "fast", fields);
  const { client } = fixture(() => current);
  const handle = bindWorkflow(client, withOperation.wire).reopen(runId);
  assert.deepEqual((await handle.observe()).fields, fields);
  current = completed(withOperation.digest, "fast", { date: "2025-02-29" });
  await assert.rejects(handle.inspect(), { outcome: "read_only" });
  for (const mutate of [
    (material) => {
      material.spec.nodes[0].operation = "pinned.v2";
    },
    (material) => {
      material.operations["pinned.v2"] = {
        ...material.operations["pinned.v1"],
        id: "pinned.v2",
      };
    },
  ]) {
    const invalid = makeRelease(false, (material) => {
      const original = JSON.parse(withOperation.wire).release.material;
      Object.assign(material, original);
      mutate(material);
    });
    await assert.rejects(parseReleaseContract(invalid.wire), {
      outcome: "read_only",
    });
  }
});

test("blocked handles can trace the latest receipt or return an empty trace", async () => {
  const { wire, digest } = makeRelease();
  const fields = { outcome: "yes" };
  const receipt = {
    id: resultId,
    node_id: "choice",
    run_id: runId,
    invocation_id: "inv_fixture",
    operation_id: "condition",
    origin: "derived",
    release_digest: digest,
    content_digest: hash(fields),
    request_digest: hash({ value: "fast" }),
    captured_at: stamp,
    integrity: "verified",
    payload: fields,
    lineage: {
      value: {
        receipt_id: null,
        source: "input",
        field: "route",
        origin: "caller",
        value_digest: hash("fast"),
      },
    },
  };
  let current = snapshot(digest, {
    status: "blocked",
    finished_at: stamp,
    reason: { code: "stale_source", message: "Stale" },
  });
  const { client } = fixture((path) =>
    path.includes("/evidence/") ? receipt : current,
  );
  const handle = bindWorkflow(client, wire).reopen(runId);
  assert.equal((await handle.observe()).state, "blocked");
  assert.deepEqual(await handle.trace(), {
    receipts: [],
    truncated: false,
    cycles: [],
  });
  current = {
    ...current,
    receipts: { choice: resultId },
    steps: [
      {
        sequence: 1,
        node_id: "choice",
        label: "Choice",
        status: "completed",
        time: stamp,
        receipt_id: resultId,
      },
    ],
  };
  assert.deepEqual((await handle.trace()).receipts, [receipt]);
  assert.deepEqual((await handle.trace({ receiptId: resultId })).receipts, [
    receipt,
  ]);
  await assert.rejects(handle.trace({ receiptId: reviewReceiptId }), {
    outcome: "not_sent",
  });
});

test("release-bound event reads validate pinned identity even on an empty page", async () => {
  const { wire, digest } = makeRelease();
  let current = {
    schema_version: 1,
    run_id: runId,
    release_id: rel,
    release_digest: digest,
    events: [],
    next_cursor: "retained_boundary",
    has_more: false,
  };
  const { client, calls } = fixture(() => current);
  const handle = bindWorkflow(client, wire).reopen(runId);
  assert.deepEqual(await handle.getEvents(), current);
  current = { ...current, release_digest: "9".repeat(64) };
  await assert.rejects(handle.eventPages().next(), { outcome: "read_only" });
  assert.equal(calls.length, 2);
  assert.ok(
    calls.every(
      (call) =>
        call.method === "GET" && call.path.endsWith("/events?limit=100"),
    ),
  );
});
