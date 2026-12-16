import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { StudioRequestError, StudioWaitTimeout } from "@workflow-studio/client";
import { Store } from "./store.mjs";
import { execute } from "./worker.mjs";
import { bind, manifest } from "./workflow.ts";

const runId = "run_" + "a".repeat(24);
const key = "example-001";
const inputs = JSON.parse(
  readFileSync(new URL("./example-input.json", import.meta.url), "utf8"),
);
const contract = JSON.parse(
  readFileSync(new URL("./release-contract.json", import.meta.url), "utf8"),
);
const results = JSON.parse(
  readFileSync(new URL("./example-result.json", import.meta.url), "utf8"),
);
const { spec } = contract.release.material;
const review = spec.nodes.find((node) => node.kind === "review");
const requiresReview = Boolean(review);

test("the pinned client checks every published result", async () => {
  const publish = spec.nodes.filter((node) => node.kind === "publish");
  assert.deepEqual(
    Object.keys(results).sort(),
    publish.map((node) => node.id).sort(),
  );
  // Simulate the application-facing response. The real binding checks the
  // publish receipt, fields and approval without contacting Studio.
  for (const [node, fields] of Object.entries(results)) {
    const run = {
      id: runId,
      release_id: manifest.release_id,
      release_digest: manifest.release_digest,
      version: manifest.release_version,
      workflow_name: spec.name,
      inputs,
      status: "completed",
      approval: review ? { status: "approved" } : null,
      receipts: { [node]: "published" },
      steps: [{ node_id: node, status: "completed", receipt_id: "published" }],
      result: {
        fields,
        origins: Object.fromEntries(
          Object.keys(fields).map((key) => [key, "synthetic_source"]),
        ),
        receipt_id: "published",
        review: review ? "approved" : "pending",
      },
    };
    if (review) run.receipts[review.id] = "reviewed";
    const handle = bind({
      usesApplicationIdentity: true,
      inspect: async () => run,
    }).reopen(runId);
    assert.deepEqual((await handle.inspect()).result.fields, fields);
    run.result.fields = { ...fields, _undeclared: true };
    await assert.rejects(handle.inspect(), {
      code: "invalid_response",
      message: /pinned workflow schema/,
    });
  }
});

const otherRunId = "run_" + "b".repeat(24);

function sameInputs() {
  return {
    submissions: 0,
    status: { state: "accepted", run_id: runId },
    validateInputs: (value) => value,
    async submit() {
      this.submissions++;
      return { id: otherRunId };
    },
    async getRequestStatus(id) {
      assert.equal(id, key);
      return this.status;
    },
    reopen(id) {
      const run = { id, inputs };
      return {
        inspect: async () => run,
        observe: async () => ({
          state: "completed",
          approved: true,
          fields: { answer: id },
          run,
        }),
      };
    },
  };
}

test("only the recorded key can bind a run with identical inputs", async (t) => {
  const directory = mkdtempSync(join(tmpdir(), "generic-key-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const path = join(directory, "worker.sqlite");
  const workflow = sameInputs();
  let store = new Store(path);
  try {
    await assert.rejects(execute(workflow, store, "submit", key, inputs), {
      code: "request_binding_conflict",
      outcome: "unknown",
    });
    assert.equal(store.read(key).run_id, null);
    store.close();
    store = new Store(path);
    assert.equal(
      (await execute(workflow, store, "recover", key)).run_id,
      runId,
    );
    workflow.status = { state: "accepted", run_id: otherRunId };
    await assert.rejects(execute(workflow, store, "consume", key), {
      code: "request_binding_conflict",
    });
    assert.equal(store.read(key).run_id, runId);
    assert.equal(store.db.prepare("SELECT * FROM effects").get(), undefined);
    workflow.status = { state: "accepted", run_id: runId };
    assert.equal(
      (await execute(workflow, store, "consume", key)).effect_recorded,
      true,
    );
    assert.equal(
      (await execute(workflow, store, "consume", key)).effect_recorded,
      false,
    );
    assert.equal(
      store.db.prepare("SELECT run_id FROM effects").get().run_id,
      runId,
    );
    assert.equal(workflow.submissions, 1);
  } finally {
    store.close();
  }
});

test("only an unused legacy acknowledgement may be repaired", async () => {
  for (const history of ["unused", "effect", "event"]) {
    const store = new Store(":memory:");
    const workflow = sameInputs();
    try {
      store.claim(key, inputs);
      store.accept(key, otherRunId);
      if (history === "effect")
        store.recordEffect(otherRunId, { answer: "old" });
      if (history === "event")
        store.recordEventPage("audit", otherRunId, [null, null], [], "cursor");
      workflow.status = { state: "unrecorded" };
      for (const action of ["consume", "replay", "recover", "events"])
        assert.equal(
          (await execute(workflow, store, action, key)).state,
          "unknown",
        );
      workflow.status = { state: "accepted", run_id: runId };
      if (history === "unused") {
        assert.equal(
          (await execute(workflow, store, "consume", key)).run_id,
          runId,
        );
        assert.equal(
          store.db.prepare("SELECT run_id FROM effects").get().run_id,
          runId,
        );
      } else {
        await assert.rejects(execute(workflow, store, "consume", key), {
          code: "request_binding_conflict",
        });
        assert.equal(store.read(key).run_id, otherRunId);
        const effect = store.db.prepare("SELECT fields FROM effects").get();
        if (history === "effect")
          assert.equal(effect.fields, '{"answer":"old"}');
        else {
          assert.equal(effect, undefined);
          assert.deepEqual(store.checkpoint("audit", otherRunId), [
            "cursor",
            null,
          ]);
        }
      }
      assert.equal(workflow.submissions, 0);
    } finally {
      store.close();
    }
  }
});

test("unknown intent survives restart and effects are recorded once", async () => {
  const directory = mkdtempSync(join(tmpdir(), "workflow-studio-worker-test-"));
  const path = join(directory, "worker.sqlite");
  const submissions = [];
  let loseAck = true;
  let recorded = false;
  let state = "awaiting_review";
  let approved = false;
  const workflow = {
    validateInputs: (value) => value,
    async submit(value, { requestKey }) {
      submissions.push([requestKey, value]);
      if (loseAck) throw new StudioRequestError("Fixture lost response.");
      recorded = true;
      return { id: runId };
    },
    async getRequestStatus(id) {
      assert.equal(id, key);
      return recorded
        ? { state: "accepted", run_id: runId }
        : { state: "unrecorded" };
    },
    reopen(id) {
      assert.equal(id, runId);
      return {
        inspect: async () => ({ id, inputs }),
        async observe() {
          if (state === "waiting") throw new StudioWaitTimeout(runId);
          return {
            state,
            run: { id, inputs },
            fields:
              state === "completed" ? Object.values(results)[0] : undefined,
            approved,
          };
        },
      };
    },
  };
  let store = new Store(path);
  try {
    assert.equal(
      (await execute(workflow, store, "submit", key, inputs)).state,
      "unknown",
    );
    const row = store.read(key);
    assert.equal(row.release_id, manifest.release_id);
    assert.equal(row.release_digest, manifest.release_digest);
    assert.deepEqual(JSON.parse(row.inputs), inputs);
    assert.equal(row.run_id, null);
    store.close();
    store = new Store(path);

    assert.equal(
      (await execute(workflow, store, "inspect", key)).state,
      "unknown",
    );
    assert.equal(
      (await execute(workflow, store, "submit", key, inputs)).state,
      "unknown",
    );
    assert.equal(submissions.length, 1);
    await assert.rejects(
      execute(workflow, store, "submit", key, { ...inputs, different: true }),
    );

    loseAck = false;
    assert.equal(
      (await execute(workflow, store, "replay", key)).state,
      "awaiting_review",
    );
    assert.deepEqual(submissions, [
      [key, inputs],
      [key, inputs],
    ]);
    assert.equal(store.read(key).run_id, runId);

    for (const nextState of ["waiting", "rejected", "blocked"]) {
      state = nextState;
      assert.equal(
        (await execute(workflow, store, "consume", key)).state,
        state,
      );
    }

    state = "completed";
    assert.equal(
      (await execute(workflow, store, "inspect", key)).effect_recorded,
      false,
    );
    if (requiresReview) {
      assert.equal(
        (await execute(workflow, store, "consume", key)).effect_recorded,
        false,
      );
    }
    approved = true;
    assert.equal(
      (await execute(workflow, store, "consume", key)).effect_recorded,
      true,
    );
    assert.equal(
      (await execute(workflow, store, "consume", key)).effect_recorded,
      false,
    );
    assert.equal((await execute(workflow, store, "replay", key)).run_id, runId);
    assert.equal(submissions.length, 2);
    assert.equal(
      store.db.prepare("SELECT COUNT(*) AS count FROM effects").get().count,
      1,
    );
  } finally {
    store.close();
    rmSync(directory, { recursive: true, force: true });
  }
});

test("event effects and checkpoints commit together", () => {
  const directory = mkdtempSync(join(tmpdir(), "workflow-studio-event-test-"));
  const store = new Store(join(directory, "worker.sqlite"));
  try {
    store.claim(key, inputs);
    store.accept(key, runId);
    const original = store.checkpoint("audit", runId);
    const first = {
      event_id: "event1",
      sequence: 1,
      type: "submitted",
      status: "queued",
    };
    const second = {
      event_id: "event2",
      sequence: 2,
      type: "worker_started",
      status: "running",
    };
    const skipped = {
      event_id: "event4",
      sequence: 4,
      type: "completed",
      status: "completed",
    };
    assert.equal(
      store.recordEventPage("audit", runId, original, [first], "cursor1"),
      1,
    );
    const checkpoint = store.checkpoint("audit", runId);
    assert.throws(() =>
      store.recordEventPage(
        "audit",
        runId,
        checkpoint,
        [second, skipped],
        "cursor4",
      ),
    );
    assert.deepEqual(store.checkpoint("audit", runId), checkpoint);
    assert.equal(
      store.db.prepare("SELECT COUNT(*) AS count FROM event_effects").get()
        .count,
      1,
    );
    assert.equal(
      store.recordEventPage("audit", runId, original, [first], "cursor1"),
      null,
    );
    assert.equal(
      store.reconcileEvents("audit", runId, checkpoint, "running"),
      true,
    );
    assert.equal(
      store.recordEventPage(
        "audit",
        runId,
        original,
        [first, second],
        "cursor2",
      ),
      1,
    );
    assert.equal(
      store.db.prepare("SELECT COUNT(*) AS count FROM event_effects").get()
        .count,
      2,
    );
  } finally {
    store.close();
    rmSync(directory, { recursive: true, force: true });
  }
});

test("by-key recovery verifies the pinned inputs and never resubmits an accepted run", async (t) => {
  const directory = mkdtempSync(join(tmpdir(), "generic-recovery-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const store = new Store(join(directory, "worker.sqlite"), {
    environment: "synthetic",
    caller: "test",
  });
  try {
    store.claim(key, inputs);
    const run = { id: runId, inputs };
    const workflow = {
      reopen(id) {
        assert.equal(id, runId);
        return {
          async inspect() {
            return run;
          },
          async observe() {
            return { state: "awaiting_review", approved: false, run };
          },
        };
      },
    };
    const lookup = async () => ({ state: "accepted", run_id: runId });
    run.inputs = { ...inputs, other: true };
    await assert.rejects(
      execute(workflow, store, "recover", key, undefined, { lookup }),
    );
    assert.equal(store.read(key).run_id, null);
    run.inputs = inputs;
    const recovered = await execute(workflow, store, "replay", key, undefined, {
      lookup,
    });
    assert.equal(recovered.run_id, runId);
    assert.equal(store.read(key).run_id, runId);
  } finally {
    store.close();
  }
});

test("a Python intent with escaped Unicode recovers without changing stored bytes", async (t) => {
  const directory = mkdtempSync(join(tmpdir(), "generic-unicode-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const store = new Store(join(directory, "worker.sqlite"), {
    environment: "synthetic",
    caller: "test",
  });
  const value = { note: "Café" };
  const serialized = '{"note":"Caf\\u00e9"}';
  try {
    store.db
      .prepare("INSERT INTO intents VALUES (?, ?, ?, ?, NULL)")
      .run(key, manifest.release_id, manifest.release_digest, serialized);
    assert.equal(store.claim(key, value)[1], false);
    assert.equal(store.read(key).inputs, serialized);
    const run = { id: runId, inputs: value };
    const workflow = {
      reopen: () => ({
        inspect: async () => run,
        observe: async () => ({
          state: "awaiting_review",
          approved: false,
          run,
        }),
      }),
    };
    const lookup = async () => ({ state: "accepted", run_id: runId });
    assert.equal(
      (await execute(workflow, store, "recover", key, undefined, { lookup }))
        .run_id,
      runId,
    );
    store.db
      .prepare("INSERT INTO effects VALUES (?, ?)")
      .run(runId, serialized);
    assert.equal(store.recordEffect(runId, value), false);
    assert.throws(() => store.recordEffect(runId, { note: "Cafe" }));
    assert.throws(() => store.claim(key, { note: "Cafe" }));
    store.db
      .prepare("UPDATE intents SET inputs = ?")
      .run(JSON.stringify(value));
    assert.throws(() => store.read(key));
  } finally {
    store.close();
  }
});
