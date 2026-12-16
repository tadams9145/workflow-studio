import { createHash } from "node:crypto";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { Client, StudioRequestError } from "@workflow-studio/client";
import { Store } from "./store.mjs";
import { execute, verifyLock } from "./worker.mjs";
import { bind, manifest } from "./workflow.ts";

const fixture = (file) =>
  JSON.parse(readFileSync(new URL(file, import.meta.url), "utf8"));
const inputs = fixture("example-input.json");
const result = fixture("example-result.json");
const key = "example-key";
const reference = "adm-" + "1".repeat(32);
const runId = "pr2-" + "2".repeat(32);
const pending = {
  ...inputs,
  state: "being_admitted",
  reference,
  workflow_id: manifest.workflow_id,
  release_id: manifest.release_id,
  release_digest: manifest.release_digest,
};
const approved = {
  ...pending,
  state: "admitted",
  run_id: runId,
  run_status: "approved",
  existing: false,
  packet_digest: result.packet_digest,
  resubmission: result.resubmission,
};

function synthetic(t) {
  const directory = mkdtempSync(join(tmpdir(), "pricing-worker-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const open = () =>
    new Store(join(directory, "worker.sqlite"), {
      environment: "synthetic",
      caller: "example",
    });
  const handle = {
    reference,
    current: approved,
    saved: result,
    reads: 0,
    async status() {
      return this.current;
    },
    async result() {
      this.reads++;
      return this.saved;
    },
  };
  const workflow = {
    submissions: 0,
    validateInputs: (value) => value,
    async submit(value, options) {
      this.submissions++;
      assert.deepEqual(value, inputs);
      assert.equal(options.recovery, false);
      const reader = open();
      try {
        assert.deepEqual(
          JSON.parse(reader.read(options.requestKey).inputs),
          inputs,
        );
      } finally {
        reader.close();
      }
      if (this.lose) throw new StudioRequestError("Synthetic loss.");
      return handle;
    },
    async recover(saved, id) {
      assert.equal(saved, this.expectedKey);
      assert.equal(id, inputs.request_id);
      if (this.denied)
        throw new StudioRequestError(
          "Denied.",
          403,
          key,
          "permission_denied",
          "rejected",
        );
      return this.unrecorded ? null : handle;
    },
    reopen(ref, id) {
      assert.equal(ref, handle.reference);
      assert.equal(id, inputs.request_id);
      return handle;
    },
  };
  async function step(action, requestKey = key) {
    workflow.expectedKey = requestKey;
    const store = open();
    try {
      return await execute(
        workflow,
        store,
        action,
        requestKey,
        action === "submit" ? inputs : undefined,
      );
    } finally {
      store.close();
    }
  }
  return { handle, workflow, step, open };
}

test("lost acknowledgement, by-key recovery, restart and one approved effect", async (t) => {
  await verifyLock();
  const { handle, workflow, step, open } = synthetic(t);
  workflow.lose = true;
  assert.equal((await step("submit")).state, "unknown");
  workflow.denied = true;
  assert.equal((await step("replay")).state, "unknown");
  workflow.denied = false;
  workflow.unrecorded = true;
  assert.equal((await step("recover")).state, "unknown");
  workflow.unrecorded = false;
  handle.current = pending;
  assert.equal((await step("replay")).state, "being_admitted");
  handle.current = approved;
  assert.equal((await step("inspect")).effect_recorded, false);
  assert.equal(handle.reads, 0);
  assert.equal((await step("consume")).effect_recorded, true);
  assert.equal((await step("consume")).effect_recorded, false);
  assert.equal(workflow.submissions, 1);
  workflow.lose = false;
  handle.reference = "adm-" + "3".repeat(32);
  handle.current = { ...approved, reference: handle.reference };
  await step("submit", "other-key");
  assert.equal((await step("consume", "other-key")).effect_recorded, false);
  const reader = open();
  try {
    assert.deepEqual(
      reader.db
        .prepare("SELECT fields FROM effects")
        .all()
        .map((row) => JSON.parse(row.fields)),
      [result],
    );
  } finally {
    reader.close();
  }
});

test("waiting, return, and expiry never read a result", async (t) => {
  const { handle, step } = synthetic(t);
  handle.current = pending;
  await step("submit");
  for (const [i, run_status] of [
    "in_review",
    "held",
    "returned",
    "expired",
  ].entries()) {
    handle.current = {
      ...approved,
      run_status,
      run_id: "pr2-" + String(i).repeat(32),
    };
    delete handle.current.packet_digest;
    const id = "example-" + run_status;
    await step("submit", id);
    assert.equal((await step("consume", id)).effect_recorded, false);
  }
  handle.current = approved;
  await assert.rejects(step("consume", "example-returned"));
  assert.equal(handle.reads, 0);
});

test("wrong pin and malformed results cannot produce an effect", async (t) => {
  const { handle, step, open } = synthetic(t);
  await step("submit");
  for (const field of [
    "request_id",
    "reference",
    "release_id",
    "release_digest",
    "workflow_id",
    "run_id",
  ]) {
    handle.current = { ...approved, [field]: "different" };
    await assert.rejects(step("consume"));
  }
  for (const change of [
    { packet_digest: "b".repeat(64) },
    { resubmission: 1 },
  ]) {
    handle.current = { ...approved, ...change };
    await assert.rejects(step("consume"));
  }
  assert.equal(handle.reads, 0);
  handle.current = approved;
  const { route, ...missing } = result;
  for (const bad of [
    missing,
    { ...result, division: "unexpected" },
    { ...result, resubmission: false },
    { ...result, packet_digest: "b".repeat(64) },
    { ...result, request_id: "other" },
    {
      ...result,
      findings: [{ rule_version: "r1", label: "source", value: 1 }],
    },
    { ...result, findings: [{ rule_version: 1, label: "source" }] },
    { ...result, findings: [{ rule_version: "r1", label: "unverified" }] },
  ]) {
    handle.saved = bad;
    await assert.rejects(step("consume"));
  }
  const reader = open();
  try {
    assert.equal(
      reader.db.prepare("SELECT count(*) AS n FROM effects").get().n,
      0,
    );
  } finally {
    reader.close();
  }
});

test("the effect rolls back if its consumed marker cannot commit", (t) => {
  const { open } = synthetic(t);
  const store = open();
  try {
    store.claim(key, inputs);
    store.accept(key, runId);
    store.db.exec(
      "CREATE TRIGGER crash BEFORE INSERT ON consumed BEGIN SELECT RAISE(ABORT, 'stop'); END",
    );
    assert.throws(() => store.recordEffect(runId, result));
    assert.equal(
      store.db.prepare("SELECT count(*) AS n FROM effects").get().n,
      0,
    );
    store.db.exec("DROP TRIGGER crash");
    assert.equal(store.recordEffect(runId, result), true);
    assert.equal(store.recordEffect(runId, result), false);
    assert.equal(
      store.db.prepare("SELECT count(*) AS n FROM consumed").get().n,
      1,
    );
  } finally {
    store.close();
  }
});

test("first refusal, lost response and abandonment remain distinct on restart", async (t) => {
  const { step, workflow } = synthetic(t);
  for (const outcome of ["not_sent", "rejected"]) {
    workflow.submit = async () => {
      throw new StudioRequestError(
        "Synthetic refusal.",
        403,
        key,
        "permission_denied",
        outcome,
      );
    };
    await assert.rejects(step("submit", "first-" + outcome), { outcome });
  }
  workflow.submit = async () => {
    throw new StudioRequestError("Unknown.");
  };
  assert.equal((await step("submit")).state, "unknown");
  workflow.giveUpRequest = async () => ({ state: "abandoned" });
  assert.equal((await step("give-up")).state, "abandoned");
  workflow.recover = async () => {
    throw new Error("Already abandoned.");
  };
  assert.equal((await step("recover")).state, "abandoned");
});

test("automatic keys bind the event, pin, caller and origin and retain old IDs", (t) => {
  const directory = mkdtempSync(join(tmpdir(), "pricing-context-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const open = (environment, caller) =>
    new Store(join(directory, "worker.sqlite"), { environment, caller });
  const event = JSON.stringify(["request_id", inputs.request_id]);
  const store = open("synthetic", "example");
  try {
    const saved = store.requestKey(event);
    assert.notEqual(saved, store.requestKey("other"));
    assert.equal(store.claim(saved, inputs, event)[1], true);
    assert.equal(store.claim(saved, inputs, event)[1], false);
    assert.throws(() => store.claim(saved, inputs, "other"));
    assert.throws(() => store.claim(saved, { request_id: "other" }, event));
    for (const other of [
      open("another", "example"),
      open("synthetic", "other"),
    ]) {
      try {
        assert.notEqual(other.requestKey(event), saved);
        assert.throws(() => other.read(saved));
      } finally {
        other.close();
      }
    }
    const legacy =
      "request-" + createHash("sha256").update(event).digest("hex");
    store.db
      .prepare("INSERT INTO intents VALUES (?, ?, ?, ?, NULL)")
      .run(
        legacy,
        manifest.release_id,
        manifest.release_digest,
        JSON.stringify(inputs),
      );
    assert.equal(store.requestKey(event), legacy);
    assert.equal(store.claim(legacy, inputs, event)[1], false);
  } finally {
    store.close();
  }
});

test("the public binding recovers a lost reply with one pinned POST", async (t) => {
  const base = "/api/pricing-review/v2/requests";
  const calls = [];
  const client = new Client(async (path, { method, body }) => {
    calls.push([method, path, body ? JSON.parse(body) : undefined]);
    if (path === "/api/session") return Response.json({ csrf: "synthetic" });
    if (path === base) throw new Error("Synthetic loss after acceptance.");
    if (path === base + "/by-key/" + key) return Response.json(pending);
    if (path === base + "/" + reference + "/status")
      return Response.json(approved);
    if (
      path ===
      base + "/" + reference + "/result?release_id=" + manifest.release_id
    )
      return Response.json(result);
    throw new Error("Unexpected request.");
  });
  t.after(() => client.close());
  await client.connect();
  const workflow = bind(client);
  const { open } = synthetic(t);
  for (const action of ["submit", "consume", "consume"]) {
    const store = open();
    try {
      const response = await execute(workflow, store, action, key, inputs);
      if (action === "submit") assert.equal(response.state, "unknown");
      else assert.equal(response.state, "approved");
    } finally {
      store.close();
    }
  }
  assert.deepEqual(
    calls.filter(([method]) => method === "POST"),
    [
      [
        "POST",
        base,
        {
          ...inputs,
          key,
          workflow_id: manifest.workflow_id,
          release_id: manifest.release_id,
        },
      ],
    ],
  );
  assert.equal(
    calls.filter(([, path]) => path === base + "/by-key/" + key).length,
    1,
  );
});

test("a different acknowledgement cannot select an earlier resubmission", async (t) => {
  const { workflow, open, step } = synthetic(t);
  const stale = {
    reference: "adm-" + "3".repeat(32),
    async status() {
      return {
        ...approved,
        reference: this.reference,
        run_id: "pr2-" + "4".repeat(32),
        resubmission: 1,
      };
    },
  };
  workflow.submit = async () => stale;
  await assert.rejects(step("submit"), {
    code: "pricing_request_mismatch",
    outcome: "unknown",
  });
  const reader = open();
  try {
    assert.equal(reader.reference(key), undefined);
    assert.equal(reader.read(key).run_id, null);
    // An older worker might have saved that acknowledgement before verifying it.
    reader.db
      .prepare("INSERT INTO admission_refs VALUES (?, ?)")
      .run(key, stale.reference);
    const consumed = await step("consume");
    assert.equal(consumed.effect_recorded, true);
    assert.equal(consumed.run_id, runId);
    assert.equal(reader.reference(key), reference);
    assert.equal(
      reader.db.prepare("SELECT run_id FROM effects").get().run_id,
      runId,
    );
  } finally {
    reader.close();
  }
});

test("a known unsent first submit can be retried with its key", async (t) => {
  const { handle, step, workflow } = synthetic(t);
  const attempts = [];
  workflow.submit = async (value, options) => {
    attempts.push(options);
    assert.deepEqual(value, inputs);
    if (attempts.length === 1)
      throw new StudioRequestError(
        "Unsent.",
        undefined,
        key,
        "application_not_sent",
        "not_sent",
      );
    return handle;
  };
  workflow.recover = async () => (attempts.length === 1 ? null : handle);
  await assert.rejects(step("submit"), { outcome: "not_sent" });
  assert.equal((await step("submit")).run_id, runId);
  assert.deepEqual(
    attempts,
    Array(2).fill({ requestKey: key, recovery: false }),
  );
});

test("explicit replay retries a claim interrupted before dispatch", async (t) => {
  const { handle, workflow, open, step } = synthetic(t);
  const store = open();
  try {
    store.claim(key, inputs);
  } finally {
    store.close();
  }
  const attempts = [];
  workflow.recover = async () => (attempts.length ? handle : null);
  workflow.submit = async (value, options) => {
    attempts.push(options);
    assert.deepEqual(value, inputs);
    return handle;
  };
  assert.equal((await step("submit")).state, "unknown");
  assert.equal((await step("recover")).state, "unknown");
  assert.equal(attempts.length, 0);
  assert.equal((await step("replay")).run_id, runId);
  assert.deepEqual(attempts, [{ requestKey: key, recovery: true }]);
});

test("an abandoned key survives loss of the give-up reply", async (t) => {
  const { workflow, step } = synthetic(t);
  workflow.lose = true;
  assert.equal((await step("submit")).state, "unknown");
  workflow.giveUpRequest = async () => {
    throw new StudioRequestError("Synthetic loss.");
  };
  assert.equal((await step("give-up")).state, "unknown");
  workflow.recover = async () => {
    throw new StudioRequestError(
      "Abandoned.",
      undefined,
      key,
      "request_abandoned",
      "read_only",
    );
  };
  assert.equal((await step("recover")).state, "abandoned");
  assert.equal((await step("replay")).state, "abandoned");
  assert.equal(workflow.submissions, 1);
});

test("a refused key retains the reason for the requester", async (t) => {
  const { handle, step } = synthetic(t);
  handle.current = {
    ...pending,
    state: "refused",
    code: "source_wait_expired",
  };
  assert.equal((await step("submit", "..")).code, "source_wait_expired");
  assert.equal((await step("consume", "..")).state, "refused");
  assert.equal(handle.reads, 0);
});
