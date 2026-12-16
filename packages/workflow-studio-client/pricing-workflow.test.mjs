import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { canonicalJson, parseWireJson, sha256 } from "./dist/canonical.js";
import * as studio from "./dist/index.js";

// Exercise the actual certified definitions without keeping a second copy of the packs.
// No Studio, store, model or HTTP service is needed.
const localPython = fileURLToPath(new URL("../../.venv/bin/python", import.meta.url));
const python =
  process.env.STUDIO_FIXTURE_PYTHON || (existsSync(localPython) ? localPython : "python");
const contracts = execFileSync(
  python,
  [
    "-B",
    "-c",
    `
from workflow_studio_sdk.contracts import ReleaseMaterial, ReleaseRecord, digest
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_server.packs import pricing_review_v2, pricing_review_v3

for pack in (pricing_review_v2.PACK, pricing_review_v3.PACK):
    kind = pack.descriptor
    for variant in kind.variants:
        spec = variant.model_copy(update={"id": "synthetic-pricing", "certified_type": kind.pin()})
        used = {node.operation for node in spec.nodes}
        material = ReleaseMaterial(
            spec=spec, team="lab", certified_type=kind.document(),
            operations={op.id: op for op in pack.operations if op.id in used},
        )
        release = ReleaseRecord(
            id="rel_" + "a" * 24, workflow_id=spec.id, version=11, material=material,
            digest=digest(material), created_at="2026-11-17T00:00:00Z",
        )
        print(ReleaseContract(schema_version=2, release=release).dumps())
`,
  ],
  { encoding: "utf8", maxBuffer: 4 * 1024 * 1024, timeout: 15000 },
)
  .trim()
  .split("\n");

const base = "/api/pricing-review/v2/requests";
const requestKey = "synthetic-key-01";
const inputs = { request_id: "SYN-ACR-01" };
const reference = "adm-" + "1".repeat(32);
const admission = { state: "being_admitted", reference };
const pin = (text) => {
  const { id, workflow_id, digest } = JSON.parse(text).release;
  return { workflow_id, release_id: id, release_digest: digest };
};
const identity = pin(contracts[0]);
const pending = { ...admission, ...inputs, ...identity };
const waiting = {
  ...pending,
  state: "admitted",
  run_id: "pr2-" + "2".repeat(32),
  existing: false,
  run_status: "in_review",
  resubmission: 0,
};
const approved = { ...waiting, run_status: "approved", packet_digest: "c".repeat(64) };
const result = {
  ...inputs,
  resubmission: 0,
  packet_digest: approved.packet_digest,
  route: "senior-review",
  approval_level: "senior",
  findings: [{ rule_version: "pricing-guideline/floor@1", label: "source" }],
};
const statusPath = `${base}/${reference}/status`;
const resultPath = `${base}/${reference}/result?release_id=${identity.release_id}`;
const byKey = `${base}/by-key/${requestKey}`;
const origin = "https://studio.example.invalid";

function application(answer) {
  const calls = [];
  const client = studio.Client.application(origin, {
    token: () => "synthetic",
    async fetch(url, { method, body }) {
      const path = url.slice(origin.length);
      calls.push([method, path, body && JSON.parse(body)]);
      return answer(path, calls.length);
    },
  });
  return { client, calls };
}

test("a lost pricing acknowledgement recovers the pending reference without another POST", async (t) => {
  const { client, calls } = application((path) => {
    if (path === base) throw new Error("Dropped the reply after admission");
    if (path === byKey) return Response.json(pending);
    if (path === statusPath) return Response.json(approved);
    if (path === resultPath) return Response.json(result);
    throw new Error("Unexpected path");
  });
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  assert.ok(workflow instanceof studio.PricingWorkflow);
  await assert.rejects(workflow.submit(inputs, { requestKey }), {
    requestKey,
    outcome: "unknown",
    code: "transport_error",
  });
  const recovered = await workflow.recover(requestKey, inputs.request_id);
  assert.equal(recovered.reference, reference);
  assert.deepEqual(await recovered.result(), result);
  assert.deepEqual(calls, [
    [
      "POST",
      base,
      {
        workflow_id: identity.workflow_id,
        release_id: identity.release_id,
        ...inputs,
        key: requestKey,
      },
    ],
    ["GET", byKey, undefined],
    ["GET", statusPath, undefined],
    ["GET", resultPath, undefined],
  ]);
});

test("a valid acknowledgement for an earlier resubmission cannot select that approval", async (t) => {
  const recorded = {
    ...approved,
    reference: "adm-" + "9".repeat(32),
    run_id: "pr2-" + "8".repeat(32),
    resubmission: 1,
    packet_digest: "b".repeat(64),
  };
  const saved = { ...result, resubmission: 1, packet_digest: recorded.packet_digest };
  const { client, calls } = application((path) => {
    if (path === base) return Response.json(admission, { status: 202 });
    if (path === byKey || path === `${base}/${recorded.reference}/status`) return Response.json(recorded);
    if (path === statusPath) return Response.json(approved);
    if (path === resultPath) return Response.json(result);
    if (path === `${base}/${recorded.reference}/result?release_id=${identity.release_id}`)
      return Response.json(saved);
    throw new Error("Unexpected path");
  });
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  const handle = await workflow.submit(inputs, { requestKey });
  assert.equal(handle.reference, reference);
  const discrepancy = { code: "pricing_request_mismatch", outcome: "unknown", requestKey };
  await assert.rejects(handle.result(), discrepancy);
  await assert.rejects(handle.status(), discrepancy);
  assert.deepEqual(calls.map(([, path]) => path), [base, byKey, byKey]);
  const recovered = await workflow.recover(requestKey, inputs.request_id);
  assert.equal(recovered.reference, recorded.reference);
  assert.deepEqual(await recovered.result(), saved);
  assert.equal(calls.filter(([method]) => method === "POST").length, 1);
});

test("an inconclusive acknowledgement check preserves the key and is retried before consumption", async (t) => {
  let answer;
  const { client, calls } = application((path) => {
    if (path === base) return Response.json(admission, { status: 202 });
    if (path === byKey) return answer();
    if (path === resultPath) return Response.json(result);
    if (path === statusPath) return Response.json(approved);
    throw new Error("Unexpected path");
  });
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  const handle = await workflow.submit(inputs, { requestKey });
  for (const [reply, code] of [
    [() => Response.json({ state: "unrecorded" }), "pricing_request_mismatch"],
    [() => Response.json({ state: "abandoned" }), "request_abandoned"],
    [() => Response.json({ ...approved, request_id: "other" }), "pricing_request_mismatch"],
    [() => Response.json({ ...approved, release_digest: "d".repeat(64) }), "pricing_release_mismatch"],
    [() => Response.json({ ...approved, resubmission: undefined }), "invalid_response"],
    [() => Response.json({ code: "unavailable" }, { status: 404 }), "unavailable"],
    [() => { throw new Error("Dropped lookup response"); }, "transport_error"],
  ]) {
    answer = reply;
    await assert.rejects(handle.result(), { code, outcome: "unknown", requestKey });
  }
  assert.ok(calls.slice(1).every(([method, path]) => method === "GET" && path === byKey));
  answer = () => Response.json(approved);
  assert.deepEqual(await handle.result(), result);
  assert.deepEqual(await handle.status(), approved);
  assert.deepEqual(calls.slice(-3).map(([, path]) => path), [byKey, resultPath, statusPath]);
});

test("a submitted handle remembers the run and resubmission established by its key", async (t) => {
  const { client, calls } = application((path) => {
    if (path === base) return Response.json(admission, { status: 202 });
    if (path === byKey) return Response.json({ ...waiting, resubmission: 1 });
    if (path === statusPath) return Response.json(approved);
    return Response.json(result);
  });
  t.after(() => client.close());
  const handle = await studio.bindPricingWorkflow(client, contracts[0]).submit(inputs, { requestKey });
  assert.deepEqual(await handle.status(), { ...waiting, resubmission: 1 });
  await assert.rejects(handle.result(), { code: "pricing_request_mismatch", outcome: "read_only" });
  assert.deepEqual(calls.map(([, path]) => path), [base, byKey, statusPath]);
});

test("a hidden or unapproved request never reaches the result endpoint", async (t) => {
  const answers = [
    pending,
    { ...pending, state: "refused", code: "request_not_available" },
    ...["queued", "in_review", "held", "returned", "expired", "closed"].map((run_status) => ({
      ...waiting,
      run_status,
    })),
    { ...approved, existing: true, release_id: "rel_" + "b".repeat(24) },
    { ...approved, release_digest: "d".repeat(64) },
    { ...approved, workflow_id: "different" },
    { ...approved, request_id: "SYN-OTHER" },
    { ...approved, reference: "adm-" + "3".repeat(32) },
    { ...approved, packet_digest: null },
    { ...approved, packet: "private" },
  ];
  const { client, calls } = application((path, index) => {
    if (path !== statusPath) return Response.json(result);
    return index <= answers.length
      ? Response.json(answers[index - 1])
      : Response.json({ code: "unavailable", message: "private" }, { status: 404 });
  });
  t.after(() => client.close());
  const workflow = new studio.PricingWorkflow(client, contracts[0]);
  for (let index = 0; index <= answers.length; index++) {
    const handle = workflow.reopen(reference, inputs.request_id);
    assert.equal(calls.length, index);
    await assert.rejects(handle.result(), (error) => {
      assert.ok(error instanceof studio.StudioRequestError);
      assert.equal(error.outcome, "read_only");
      assert.doesNotMatch(error.message, /private/);
      return true;
    });
  }
  assert.deepEqual(calls, Array(answers.length + 1).fill(["GET", statusPath, undefined]));
});

test("every certified pricing variant can check, submit, wait and reopen its exact release", async (t) => {
  assert.equal(contracts.length, 8);
  for (const text of contracts) {
    const release = pin(text);
    const eligibility = {
      ...release,
      eligible: true,
      reason: "active",
      replacement_id: null,
      replacement_version: null,
    };
    const check = `/api/releases/${release.release_id}/eligibility?workflow_id=${release.workflow_id}`;
    const { client, calls } = application((path) => {
      if (path === check) return Response.json(eligibility);
      if (path === base) return Response.json(admission, { status: 202 });
      if (path === byKey) return Response.json({ ...waiting, ...release });
      if (path === statusPath) return Response.json({ ...approved, ...release });
      if (path === resultPath) return Response.json(result);
      throw new Error("Unexpected path");
    });
    t.after(() => client.close());
    const contract = await studio.parseReleaseContract(text);
    const workflow = studio.bindPricingWorkflow(client, contract);
    assert.deepEqual(await workflow.checkRelease(), eligibility);
    const value = { ...inputs };
    const submit = workflow.submit(value, { requestKey });
    value.request_id = "SYN-CHANGED";
    const handle = await submit;
    assert.equal(handle.reference, reference);
    assert.deepEqual(await handle.status(), { ...waiting, ...release });
    assert.equal(calls[1][2].request_id, inputs.request_id);
    assert.equal(calls[1][2].release_id, release.release_id);
    const reopened = workflow.reopen(reference, inputs.request_id);
    assert.deepEqual(await reopened.result(), result);
    assert.deepEqual(
      calls.map(([, path]) => path),
      [check, base, byKey, statusPath, resultPath],
    );
  }
});

test("the release check reports the server reason and any replacement without changing pins", async (t) => {
  let answer;
  const { client, calls } = application(() => Response.json(answer));
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  for (const reason of ["published", "suspended", "declined", "retired", "pricing_source_unavailable"]) {
    answer = { ...identity, eligible: false, reason, replacement_id: null, replacement_version: null };
    assert.deepEqual(await workflow.checkRelease(), answer);
    answer = { ...answer, replacement_id: "rel_" + "e".repeat(24), replacement_version: 10 };
    if (reason === "pricing_source_unavailable") {
      await assert.rejects(workflow.checkRelease(), { code: "invalid_response" });
    } else {
      assert.deepEqual(await workflow.checkRelease(), answer);
    }
  }
  assert.ok(calls.every(([, path]) => path.includes("/" + identity.release_id + "/eligibility?")));
  answer = {
    ...identity, eligible: false, reason: "retired", replacement_id: "rel_" + "b".repeat(24),
    replacement_version: JSON.parse(contracts[0]).release.version,
  };
  await assert.rejects(workflow.checkRelease(), { code: "invalid_response" });
});

test("legacy keys keep their raw submission identity and use stable recovery paths", async (t) => {
  const { client, calls } = application((path) =>
    path === base ? Response.json(admission, { status: 202 }) : Response.json(pending),
  );
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  for (const [key, segment] of [[".", "~1"], ["..", "~2"], ["...", "..."], ["a:b", "a:b"]]) {
    const path = base + "/by-key/" + segment;
    assert.equal((await workflow.submit(inputs, { requestKey: key })).reference, reference);
    assert.equal((await workflow.recover(key, inputs.request_id)).reference, reference);
    assert.deepEqual(await workflow.giveUpRequest(key), pending);
    assert.deepEqual(calls.slice(-3), [
      ["POST", base, { workflow_id: identity.workflow_id, release_id: identity.release_id, ...inputs, key }],
      ["GET", path, undefined],
      ["POST", path + "/give-up", undefined],
    ]);
    assert.equal(new URL(path, origin).pathname, path);
  }
});

test("strict saved fields and approved request, resubmission and packet identity precede consumption", async (t) => {
  let body = result;
  const { client, calls } = application((path) => {
    if (path === statusPath) return Response.json(approved);
    return typeof body === "string" ? new Response(body) : Response.json(body);
  });
  t.after(() => client.close());
  const handle = studio
    .bindPricingWorkflow(client, contracts[0])
    .reopen(reference, inputs.request_id);
  for (body of [
    ...Object.keys(result).map((key) => ({ ...result, [key]: undefined })),
    { ...result, request_id: "SYN-OTHER" },
    { ...result, resubmission: 1 },
    { ...result, packet_digest: "4".repeat(64) },
    { ...result, resubmission: false },
    { ...result, route: "unknown" },
    { ...result, approval_level: 1 },
    { ...result, agreement_id: "private" },
    { ...result, findings: null },
    { ...result, findings: [null] },
    { ...result, findings: [{ label: "source" }] },
    { ...result, findings: [{ rule_version: "a", label: "other" }] },
    { ...result, findings: Array(51).fill(result.findings[0]) },
    ...["rule", "table@0/line", "Table/line@1", "rule@1/line@2", "table@1/line:foo",
        "table/" + "x".repeat(65) + "@1", "rule@" + "1".repeat(17) + "/line"].map(
      (rule_version) => ({ ...result, findings: [{ rule_version, label: "source" }] }),
    ),
    { ...result, findings: [{ rule_version: 2, label: "AI-assisted" }] },
    { ...result, findings: [{ ...result.findings[0], text: "private" }] },
    JSON.stringify(result).replace('"resubmission":0', '"resubmission":0.0'),
    JSON.stringify(result).replace('"label":', '"label":"private","label":'),
  ])
    await assert.rejects(handle.result(), { outcome: "read_only" });
  body = { ...result, findings: [{ rule_version: "table@1/line", label: "AI-assisted" }] };
  assert.deepEqual(await handle.result(), body);
  body = { ...result, findings: Array(50).fill(result.findings[0]) };
  assert.deepEqual(await handle.result(), body);
  assert.ok(calls.every(([, path], index) => path === (index % 2 ? resultPath : statusPath)));
});

test("a previously observed run and approved digest cannot be swapped between status and result", async (t) => {
  let current = approved;
  const { client, calls } = application((path) =>
    Response.json(path === resultPath ? result : current),
  );
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  const handle = await workflow.recover(requestKey, inputs.request_id);
  for (const change of [
    { run_id: "pr2-" + "e".repeat(32) },
    { resubmission: 3 },
    { packet_digest: "d".repeat(64) },
    { run_status: "returned" },
  ]) {
    current = { ...approved, ...change };
    await assert.rejects(handle.result(), { outcome: "read_only" });
  }
  assert.ok(calls.every(([, path]) => path !== resultPath));
});

test("overlapping reads retain the newest verified decision without permitting a later regression", async (t) => {
  for (const stale of [pending, waiting]) {
    const started = Promise.withResolvers();
    const delayed = Promise.withResolvers();
    const { client, calls } = application((path, index) => {
      if (index === 1) {
        started.resolve();
        return delayed.promise;
      }
      if (index === 3) return Response.json(stale);
      return Response.json(path === resultPath ? result : approved);
    });
    t.after(() => client.close());
    const handle = studio.bindPricingWorkflow(client, contracts[0]).reopen(reference, inputs.request_id);
    const first = handle.status();
    await started.promise;
    const observed = await handle.status();
    assert.deepEqual(observed, approved);
    observed.run_status = "held";
    delayed.resolve(Response.json(stale));
    assert.deepEqual(await first, approved);
    await assert.rejects(handle.status(), { code: "pricing_request_mismatch" });
    assert.deepEqual(await handle.result(), result);
    assert.equal(calls.length, 5);
  }
});

test("overlapping reads still reject conflicting identities, transitions and terminal decisions", async (t) => {
  for (const [late, code] of [
    [{ ...pending, request_id: "different" }, "pricing_request_mismatch"],
    [{ ...waiting, run_id: "pr2-" + "4".repeat(32) }, "pricing_request_mismatch"],
    [{ ...waiting, resubmission: 1 }, "pricing_request_mismatch"],
    [{ ...waiting, existing: true }, "pricing_request_mismatch"],
    [{ ...waiting, run_status: "returned" }, "pricing_request_mismatch"],
    [{ ...approved, packet_digest: "d".repeat(64) }, "packet_digest_mismatch"],
  ]) {
    const started = Promise.withResolvers();
    const delayed = Promise.withResolvers();
    const { client } = application((path, index) => {
      if (index !== 1) return Response.json(approved);
      started.resolve();
      return delayed.promise;
    });
    t.after(() => client.close());
    const handle = studio.bindPricingWorkflow(client, contracts[0]).reopen(reference, inputs.request_id);
    const first = handle.status();
    await started.promise;
    assert.deepEqual(await handle.status(), approved);
    delayed.resolve(Response.json(late));
    await assert.rejects(first, { code, outcome: "read_only" });
    assert.deepEqual(await handle.status(), approved);
  }
});

test("only an unused pricing key may be abandoned and recovery validates the matching intent", async (t) => {
  const unused = { state: "unrecorded" };
  const abandoned = { state: "abandoned" };
  let answer = unused;
  const { client, calls } = application(() => Response.json(answer));
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  assert.equal(await workflow.recover(requestKey, inputs.request_id), null);
  answer = abandoned;
  assert.deepEqual(await workflow.giveUpRequest(requestKey), abandoned);
  await assert.rejects(workflow.recover(requestKey, inputs.request_id), {
    code: "request_abandoned",
    requestKey,
  });
  answer = pending;
  assert.deepEqual(await workflow.giveUpRequest(requestKey), pending);
  answer = approved;
  assert.deepEqual(await workflow.giveUpRequest(requestKey), approved);
  assert.deepEqual(calls.slice(0, 5), [
    ["GET", byKey, undefined],
    ["POST", byKey + "/give-up", undefined],
    ["GET", byKey, undefined],
    ["POST", byKey + "/give-up", undefined],
    ["POST", byKey + "/give-up", undefined],
  ]);
  await assert.rejects(workflow.recover(requestKey, "SYN-OTHER"), {
    code: "pricing_request_mismatch",
  });
  answer = { ...approved, release_id: "rel_" + "d".repeat(24), existing: true };
  await assert.rejects(workflow.recover(requestKey, inputs.request_id), {
    code: "pricing_release_mismatch",
  });
  await assert.rejects(workflow.giveUpRequest(requestKey), {
    code: "pricing_release_mismatch",
    outcome: "unknown",
    requestKey,
  });
  answer = { ...abandoned, reference };
  await assert.rejects(workflow.giveUpRequest(requestKey), { outcome: "unknown", requestKey });
  answer = unused;
  await assert.rejects(workflow.giveUpRequest(requestKey), {
    outcome: "unknown", code: "invalid_response", requestKey,
  });
});

test("a malformed admission stays unknown and a denied replay cannot erase uncertainty", async (t) => {
  let reply;
  const { client } = application(() => reply());
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  for (const value of [
    null,
    {},
    { ...admission, reference: "adm-123" },
    { ...admission, state: "admitted" },
    { ...admission, run_id: waiting.run_id },
  ]) {
    reply = () => Response.json(value, { status: 202 });
    await assert.rejects(workflow.submit(inputs, { requestKey }), {
      requestKey,
      code: "invalid_response",
      outcome: "unknown",
    });
  }
  for (const [status, code] of [
    [403, "application_not_registered"],
    [401, "token_invalid"],
    [403, "caller_blocked"],
    [409, "request_key_reused"],
    [409, "pricing_v2_release_invalid"],
    [409, "pricing_release_mismatch"],
    [503, "pricing_source_unavailable"],
    [409, "request_abandoned"],
    [409, "release_retired"],
  ]) {
    reply = () => Response.json({ code, message: "private" }, { status });
    await assert.rejects(workflow.submit(inputs, { requestKey }), {
      requestKey,
      code,
      outcome: "rejected",
    });
    await assert.rejects(workflow.submit(inputs, { requestKey, recovery: true }), {
      requestKey,
      code,
      outcome: "unknown",
    });
  }
  reply = () => Response.json({ code: "pricing_source_unavailable" }, { status: 500 });
  await assert.rejects(workflow.submit(inputs, { requestKey }), {
    requestKey,
    code: "request_failed",
    outcome: "unknown",
  });
  reply = () => Response.json({ code: "request_key_reused" }, { status: 500 });
  await assert.rejects(workflow.submit(inputs, { requestKey }), {
    requestKey,
    code: "request_failed",
    outcome: "unknown",
  });
});

test("a local failure on replay cannot settle a prior pricing request", async (t) => {
  const client = studio.Client.application(origin, {
    token() { throw new Error("Unavailable"); },
    fetch() { throw new Error("Unexpected dispatch"); },
  });
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  await assert.rejects(workflow.submit(inputs, { requestKey }), {
    requestKey, outcome: "not_sent",
  });
  await assert.rejects(workflow.submit(inputs, { requestKey, recovery: true }), {
    requestKey, outcome: "unknown",
  });
});

test("pricing reports a proposed replacement without submitting against it", async (t) => {
  const replacementId = "rel_" + "f".repeat(24);
  const { client, calls } = application(() =>
    Response.json({
      code: "release_retired", replacement_id: replacementId, replacement_version: 12,
    }, { status: 409 }),
  );
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  await assert.rejects(workflow.submit(inputs, { requestKey }), {
    requestKey, outcome: "rejected", code: "release_retired", replacementId, replacementVersion: 12,
  });
  assert.equal(calls.length, 1);
  assert.equal(calls[0][2].release_id, identity.release_id);
});

test("inputs and keys are validated without sending or exposing local content", async (t) => {
  const { client, calls } = application(() => Response.json(admission));
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  for (const invalid of [
    null,
    [],
    {},
    { ...inputs, private: "extra" },
    { request_id: "a".repeat(129) },
    { request_id: true },
    { request_id: "SYN/request" },
    { request_id: "private\n" },
    Object.defineProperty({ ...inputs }, "hidden", { value: 1 }),
    {
      get request_id() {
        throw new Error("private");
      },
    },
  ]) {
    assert.throws(() => workflow.validateInputs(invalid), {
      code: "invalid_inputs",
      outcome: "not_sent",
    });
    await assert.rejects(workflow.submit(invalid, { requestKey }), {
      requestKey,
      code: "invalid_inputs",
      outcome: "not_sent",
    });
  }
  for (const key of [undefined, "", "~1", "~2", "/", "%2E", "key\n", "x".repeat(129)]) {
    await assert.rejects(workflow.submit(inputs, { requestKey: key }), { outcome: "not_sent" });
    await assert.rejects(workflow.recover(key, inputs.request_id), { outcome: "not_sent" });
    await assert.rejects(workflow.giveUpRequest(key), { outcome: "not_sent" });
  }
  assert.throws(() => workflow.reopen(reference + "/status", inputs.request_id), {
    outcome: "not_sent",
  });
  assert.throws(() => workflow.reopen(reference, ""), { outcome: "not_sent" });
  assert.equal(calls.length, 0);
});

test("tampered material, future and self-consistent substitute type pins fail before any caller operation", async (t) => {
  const { client, calls } = application(() => Response.json(admission));
  t.after(() => client.close());
  const text = contracts[0];
  const damaged = text.replace(identity.release_digest, "f".repeat(64));
  const workflow = studio.bindPricingWorkflow(client, damaged);
  await assert.rejects(workflow.checkRelease(), { outcome: "read_only" });
  await assert.rejects(workflow.submit(inputs, { requestKey }), {
    requestKey,
    outcome: "not_sent",
  });
  await assert.rejects(workflow.recover(requestKey, inputs.request_id), { outcome: "read_only" });
  await assert.rejects(workflow.giveUpRequest(requestKey), { requestKey, outcome: "not_sent" });
  await assert.rejects(workflow.reopen(reference, inputs.request_id).result(), {
    outcome: "read_only",
  });
  assert.throws(() => studio.bindPricingWorkflow(client, JSON.parse(text)));
  for (const update of [{ version: 4 }, { label: "Substitute" }, { id: "other-type" }]) {
    const document = parseWireJson(text);
    const material = document.release.material;
    const type = Object.assign(material.certified_type, update);
    material.spec.certified_type = {
      id: type.id,
      version: type.version,
      digest: await sha256(type),
    };
    document.release.digest = await sha256(material);
    const source = canonicalJson(document);
    await studio.parseReleaseContract(source);
    assert.throws(() => studio.bindPricingWorkflow(client, source), { code: "invalid_response" });
  }
  assert.equal(calls.length, 0);
});

test("historical pricing contracts remain readable but cannot be used for new submissions", async (t) => {
  const { client, calls } = application(() => Response.json(admission));
  t.after(() => client.close());
  for (const text of [contracts[0], contracts[4]]) {
    const source = parseWireJson(text);
    const { material } = source.release;
    delete material.certified_type.capabilities;
    material.spec.certified_type.digest = await sha256(material.certified_type);
    source.release.digest = await sha256(material);
    const old = await studio.parseReleaseContract(canonicalJson(source));
    assert.throws(() => studio.bindPricingWorkflow(client, old), { code: "invalid_response" });
    assert.throws(() => studio.bindWorkflow(client, old), { code: "invalid_response" });
    assert.throws(() => studio.bindWorkflow(client, text), { code: "invalid_response" });
  }
  assert.equal(calls.length, 0);
});

test("a self-consistent replacement operation cannot use the installed pricing protocol", async (t) => {
  const { client, calls } = application(() => Response.json(admission));
  t.after(() => client.close());
  const document = parseWireJson(contracts[0]);
  const { material } = document.release;
  Object.values(material.operations)[0].label = "Changed";
  document.release.digest = await sha256(material);
  const source = canonicalJson(document);
  for (const contract of [source, await studio.parseReleaseContract(source)]) {
    const workflow = studio.bindPricingWorkflow(client, contract);
    await assert.rejects(workflow.checkRelease(), { code: "invalid_response" });
    await assert.rejects(workflow.submit(inputs, { requestKey }), { outcome: "not_sent" });
    await assert.rejects(workflow.recover(requestKey, inputs.request_id), { code: "invalid_response" });
  }
  assert.equal(calls.length, 0);
});

test("a result read rechecks access even after an observed approval and never falls back to a packet", async (t) => {
  const hidden = () => Response.json({ code: "unavailable", message: "private" }, { status: 404 });
  const { client, calls } = application((path, index) =>
    index === 1 || (index === 3 && path === statusPath) ? Response.json(approved) : hidden(),
  );
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  const handle = workflow.reopen(reference, inputs.request_id);
  const observed = await handle.status();
  observed.packet_digest = "f".repeat(64);
  for (let attempt = 0; attempt < 2; attempt++) {
    await assert.rejects(handle.result(), (error) => {
      assert.equal(error.code, "unavailable");
      assert.equal(error.outcome, "read_only");
      assert.doesNotMatch(error.message, /private/);
      return true;
    });
  }
  await assert.rejects(workflow.recover(requestKey, inputs.request_id), {
    requestKey,
    code: "unavailable",
    outcome: "read_only",
  });
  assert.deepEqual(
    calls.map(([, path]) => path),
    [statusPath, statusPath, statusPath, resultPath, byKey],
  );
});

test("loopback uses the same eligibility, recovery and result paths for an existing namespaced key", async (t) => {
  const key = "synthetic:invoice.01";
  const eligibility = {
    ...identity,
    eligible: false,
    reason: "retired",
    replacement_id: "rel_" + "b".repeat(24),
    replacement_version: 13,
  };
  const paths = [];
  const transport = studio.createLoopbackTransport("http://127.0.0.1:8123", {
    async fetch(url) {
      const path = url.slice("http://127.0.0.1:8123".length);
      paths.push(path);
      if (path.includes("/eligibility?")) return Response.json(eligibility);
      if (path === resultPath) return Response.json(result);
      return Response.json(approved);
    },
  });
  const client = new studio.Client(transport);
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  assert.deepEqual(await workflow.checkRelease(), eligibility);
  const handle = await workflow.recover(key, inputs.request_id);
  assert.deepEqual(await handle.result(), result);
  assert.deepEqual(paths, [
    `/api/releases/${identity.release_id}/eligibility?workflow_id=${identity.workflow_id}`,
    base + "/by-key/" + key,
    statusPath,
    resultPath,
  ]);
});

test("malformed and contradictory status fields are rejected before being displayed", async (t) => {
  let answer;
  const { client } = application(() =>
    typeof answer === "string" ? new Response(answer) : Response.json(answer),
  );
  t.after(() => client.close());
  const workflow = studio.bindPricingWorkflow(client, contracts[0]);
  for (answer of [
    ...Object.keys(approved).map((name) => ({ ...approved, [name]: undefined })),
    { ...approved, run_id: "pr2-invalid" },
    { ...approved, run_status: "completed" },
    { ...approved, existing: 1 },
    { ...approved, resubmission: -1 },
    { ...approved, resubmission: 0.5 },
    { ...approved, resubmission: Number.MAX_SAFE_INTEGER + 1 },
    { ...waiting, packet_digest: approved.packet_digest },
    { ...pending, state: "refused", code: "outside_scope" },
    { ...pending, code: "request_not_available" },
    { ...pending, run_id: waiting.run_id },
    { ...waiting, state: "being_admitted" },
    JSON.stringify(approved).replace('"resubmission":0', '"resubmission":0e0'),
  ]) {
    await assert.rejects(workflow.reopen(reference, inputs.request_id).status(), {
      outcome: "read_only",
    });
  }
  for (answer of [
    pending,
    { ...pending, state: "refused", code: "request_not_available" },
    { ...pending, state: "refused", code: "source_wait_expired" },
    ...["queued", "held", "in_review", "expired", "closed", "returned"].map((run_status) => ({
      ...waiting,
      run_status,
    })),
    approved,
  ])
    assert.deepEqual(await workflow.reopen(reference, inputs.request_id).status(), answer);
});

test("two active releases stay distinct after a restart, retirement and an explicit replay", async (t) => {
  const original = contracts[0];
  const successorId = "rel_" + "5".repeat(24);
  const next = parseWireJson(original);
  Object.assign(next.release, { id: successorId, version: 12 });
  const successor = canonicalJson(next);
  let retired = false;
  const answer = (path) => {
    if (path === base) return Response.json(admission, { status: 202 });
    if (path === byKey || path === statusPath)
      return Response.json({ ...approved, existing: true });
    if (path === resultPath) return Response.json(result);
    const current = path.includes(successorId) ? pin(successor) : identity;
    return Response.json(
      retired && current === identity
        ? {
            ...identity,
            eligible: false,
            reason: "retired",
            replacement_id: successorId,
            replacement_version: 12,
          }
        : {
            ...current,
            eligible: true,
            reason: "active",
            replacement_id: null,
            replacement_version: null,
          },
    );
  };
  const first = application(answer);
  t.after(() => first.client.close());
  const a = studio.bindPricingWorkflow(first.client, original);
  assert.equal((await a.checkRelease()).eligible, true);
  const accepted = await a.submit(inputs, { requestKey });
  first.client.close();

  const second = application(answer);
  t.after(() => second.client.close());
  const b = studio.bindPricingWorkflow(second.client, successor);
  assert.equal((await b.checkRelease()).eligible, true);
  await assert.rejects(b.recover(requestKey, inputs.request_id), {
    code: "pricing_release_mismatch",
  });
  await assert.rejects(b.reopen(accepted.reference, inputs.request_id).status(), {
    code: "pricing_release_mismatch",
  });
  retired = true;
  const restarted = studio.bindPricingWorkflow(second.client, original);
  assert.equal((await restarted.checkRelease()).replacement_id, successorId);
  const replay = await restarted.submit(inputs, { requestKey, recovery: true });
  assert.deepEqual(await replay.result(), result);
  const posts = [...first.calls, ...second.calls].filter(([method]) => method === "POST");
  assert.equal(posts.length, 2);
  assert.deepEqual(posts[0], posts[1]);
  assert.equal(posts[1][2].release_id, identity.release_id);
});
