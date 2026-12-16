import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const { outputFiles: [bundle] } = await build({
  stdin: {
    contents: `
      export * from "./src/case-run.ts";
      export * from "./src/held-work.ts";
      export * from "./src/request-recovery.ts";
      export * from "./src/type-cases.ts";
      export * from "./src/pricing-request.ts";
    `,
    resolveDir: root,
    loader: "ts",
  },
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  logLevel: "silent",
});
const ui = await import(`data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`);

const key = "synthetic-attempt-key";
const runId = `run_${"a".repeat(24)}`;

function unknownAttempt() {
  const work = new ui.HeldWork();
  const slot = work.slot("synthetic-identity", "request:retail");
  const id = ui.startAttempt(slot, { age: 65 }, key, { releaseId: "release" });
  ui.settleAttempt(slot, id, { state: "unknown", message: "Lost answer" });
  return { work, slot };
}

test("an accepted scoped status stands without a run detail read", async () => {
  for (const giveUp of [false, true]) {
    const { slot } = unknownAttempt();
    const calls = [];
    await ui.recoverRequest(slot, async (...args) => {
      calls.push(args);
      return { state: "accepted", run_id: runId, status: "queued" };
    }, giveUp);
    assert.deepEqual(calls, [giveUp
      ? ["/submissions/by-key/give-up", "POST", { key }]
      : [`/submissions/by-key/${key}`]]);
    assert.equal(slot.get().state, "accepted");
    assert.deepEqual(slot.get().run, { id: runId, status: "queued" });
    assert.equal(slot.get().key, key);
  }
});

test("only an explicit abandoned scope answer releases an unanswered key", async () => {
  for (const response of [undefined, { state: "unrecorded" }, { state: "abandoned", extra: 1 }]) {
    const { slot } = unknownAttempt();
    await ui.recoverRequest(slot, async () => response, true);
    assert.equal(slot.get().state, "unknown");
    assert.equal(slot.get().key, key);
  }
  const { slot } = unknownAttempt();
  await ui.recoverRequest(slot, async () => { throw Error("503"); }, true);
  assert.equal(slot.get().state, "unknown");
  await ui.recoverRequest(slot, async () => ({ state: "unrecorded" }), false);
  assert.equal(slot.get().state, "unknown");
  await ui.recoverRequest(slot, async () => ({ state: "abandoned" }), true);
  assert.equal(slot.get().state, "ended");
  assert.deepEqual(slot.get().values, { age: 65 });
});

test("a status answer from a previous sign-in leaves the new identity untouched", async () => {
  const { work, slot } = unknownAttempt();
  let finish;
  const pending = ui.recoverRequest(slot, () => new Promise((done) => { finish = done; }), true);
  assert.equal(slot.get().state, "pending");
  const next = work.slot("another-identity", "request:retail");
  finish({ state: "abandoned" });
  await pending;
  assert.equal(next.get(), undefined);
});

test("only case runs get a longer deadline and 15 seconds is still pending", async (t) => {
  for (const path of ["/workflows/ticket/cases/test", "/workflows/pricing/pricing-cases/test"])
    assert.equal(ui.requestDeadline(path, "POST"), 60_000);
  assert.equal(ui.requestDeadline("/workflows/ticket/cases?revision=1", "GET"), 15_000);
  assert.equal(ui.requestDeadline("/submissions", "POST"), 15_000);
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let finish;
  let slow = 0;
  const waiting = ui.observeCaseRun(new Promise((resolve) => { finish = resolve; }), () => slow++);
  t.mock.timers.tick(14_999);
  assert.equal(slow, 0);
  t.mock.timers.tick(1);
  assert.equal(slow, 1);
  finish("saved");
  assert.equal(await waiting, "saved");
  assert.equal(ui.caseRunUnknown(new Error("Timed out")), true);
  assert.equal(ui.caseRunUnknown({ outcome: "rejected" }), false);
});

test("a check reconciles an unknown run only with newer saved results for the same cases", () => {
  const first = { ran_at: "first", results_digest: "same" };
  const second = { ...first, ran_at: "second" };
  const before = ui.savedCaseRun(first);
  const submitted = [{ name: "one", form: { age: "65", priority: "normal" } }];
  const saved = [{ form: { priority: "normal", age: "65" }, name: "one" }];
  assert.equal(ui.matchesNewCaseRun(before, first, submitted, saved), false);
  assert.equal(ui.matchesNewCaseRun(before, second, submitted, [{ name: "different" }]), false);
  assert.equal(ui.matchesNewCaseRun(before, second, submitted, saved), true);
});

test("a lost answer for saved cases blocks identity changes as a run and does not follow a new revision", async () => {
  const work = new ui.HeldWork();
  const slot = work.slot("synthetic-identity", "cases:ticket");
  const cases = [{ name: "example" }];
  let finish;
  const generation = ui.beginCaseRun(slot, 1, cases);
  const running = slot.during(new Promise((resolve) => { finish = resolve; }));
  assert.deepEqual(work.holding(), { waiting: true, answered: false, edits: false });
  assert.equal(ui.carryCaseEdits(slot, 1), undefined);
  ui.holdUncertainCaseRun(slot, generation, undefined, cases);
  finish();
  await running;
  assert.deepEqual(work.holding(), { waiting: true, answered: false, edits: false });
  assert.deepEqual(ui.carryCaseEdits(slot, 1), cases);
  assert.equal(ui.carryCaseEdits(slot, 2), undefined);
  assert.deepEqual(work.holding(), { waiting: false, answered: false, edits: false });
});

test("case forms preserve authored choices and normalize typed inputs like requests", () => {
  const fields = [{ name: "level", kind: "choice" }, { name: "age", kind: "text" }];
  const [item] = ui.casesBody(1, [{
    name: "one", form: { level: " normal ", age: " 12 " }, expected: {},
  }], fields).cases;
  assert.deepEqual(item.form, { level: " normal ", age: "12" });
  assert.equal(ui.requestedPrice(" 12 "), "12.00");
});
