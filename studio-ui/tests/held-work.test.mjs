// Work a person may not lose by moving between views: a request whose outcome is unknown and
// unrun case edits. It is kept in memory for the signed-in identity only.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `export * from "./src/held-work.ts";`,
    resolveDir: root,
    loader: "ts",
  },
  absWorkingDir: root,
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  logLevel: "silent",
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

test("only a request whose outcome is unknown is held", () => {
  assert.equal(ui.holdsRequest("unknown"), true);
  assert.equal(ui.holdsRequest("accepted"), false);
  assert.equal(ui.holdsRequest("refused"), false);
});

test("held work belongs to the identity that left it", () => {
  const memory = new ui.HeldWork();
  const attempt = { releaseId: "rel_1", body: { form: { age: "12" }, idempotency_key: "key-1" } };
  memory.slot("lab:requester", "request:ticket-desk").hold(attempt);
  assert.equal(memory.slot("lab:requester", "request:ticket-desk").get(), attempt);
  // Another form of the same person holds nothing.
  assert.equal(memory.slot("lab:requester", "request:finance-acr-demo-v1").get(), undefined);
  // A different identity signing in sees nothing, and what was held is gone for good.
  assert.equal(memory.slot("lab:analyst", "request:ticket-desk").get(), undefined);
  assert.equal(memory.slot("lab:requester", "request:ticket-desk").get(), undefined);
});

test("held work is dropped once reconciled, and everything on sign-out", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:requester", "request:ticket-desk");
  slot.hold({ key: "a" });
  slot.drop();
  assert.equal(slot.get(), undefined);
  memory.slot("lab:requester", "request:ticket-desk").hold({ key: "b" });
  memory.slot("lab:requester", "cases:ticket-desk").hold({ revision: 2, cases: [] });
  memory.signOut();
  assert.equal(memory.slot("lab:requester", "request:ticket-desk").get(), undefined);
  assert.equal(memory.slot("lab:requester", "cases:ticket-desk").get(), undefined);
});

test("a slot taken for one identity stops working once another identity signs in", () => {
  const memory = new ui.HeldWork();
  const first = memory.slot("lab:requester", "request:ticket-desk");
  memory.slot("lab:reviewer", "request:ticket-desk");
  // A late answer for the first person cannot hold work for the second.
  first.hold({ key: "late" });
  assert.equal(first.get(), undefined);
  assert.equal(memory.slot("lab:reviewer", "request:ticket-desk").get(), undefined);
});

test("unrun case edits are kept for their revision only", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:analyst", "cases:ticket-desk");
  const cases = [{ name: "a" }];
  ui.holdCaseEdits(slot, 2, cases);
  assert.equal(ui.heldCaseEdits(slot, 2), cases);
  // A new revision of the draft drops edits made to the earlier one.
  assert.equal(ui.heldCaseEdits(slot, 3), undefined);
  assert.equal(ui.heldCaseEdits(slot, 2), undefined);
});

test("a slot from an earlier sign-in holds nothing, even when the same person signs in again", () => {
  const memory = new ui.HeldWork();
  const first = memory.slot("lab:requester", "request:ticket-desk");
  memory.signOut();
  memory.slot("lab:reviewer", "request:ticket-desk");
  memory.signOut();
  const again = memory.slot("lab:requester", "request:ticket-desk");
  // A late callback of the first session writes nowhere, and reads nothing.
  first.hold({ key: "late" });
  assert.equal(again.get(), undefined);
  assert.equal(first.get(), undefined);
  first.drop();
  again.hold({ key: "new" });
  assert.deepEqual(again.get(), { key: "new" });
  assert.equal(first.get(), undefined);
  // An identity change without a sign-out also ends the earlier session's slots.
  memory.slot("lab:analyst", "request:ticket-desk");
  const back = memory.slot("lab:requester", "request:ticket-desk");
  again.hold({ key: "stale" });
  assert.equal(back.get(), undefined);
});

test("a request attempt is held while pending, and only that attempt may settle it", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:requester", "request:ticket-desk");
  const seen = [];
  const stop = slot.subscribe(() => seen.push(slot.get()?.state ?? "none"));
  const intent = { releaseId: "rel_1", body: { form: { age: "12" }, idempotency_key: "key-1" } };
  const first = ui.beginAttempt(slot, intent);
  assert.deepEqual(slot.get(), { id: first, intent, state: "pending" });
  // No answer for another attempt changes it.
  assert.equal(ui.settleAttempt(slot, first + 100, { state: "unknown", message: "Lost." }), false);
  assert.equal(slot.get().state, "pending");
  assert.equal(ui.settleAttempt(slot, first, { state: "unknown", message: "Lost." }), true);
  assert.deepEqual(slot.get(), { id: first, intent, state: "unknown", message: "Lost." });
  // A retry is a new attempt with the same request; the earlier attempt's late answer is ignored.
  const retry = ui.beginAttempt(slot, intent);
  assert.notEqual(retry, first);
  assert.equal(ui.settleAttempt(slot, first, { state: "accepted", run: { id: "run_old" } }), false);
  assert.equal(slot.get().state, "pending");
  assert.equal(ui.settleAttempt(slot, retry, { state: "accepted", run: { id: "run_1" } }), true);
  assert.deepEqual(slot.get().run, { id: "run_1" });
  assert.deepEqual(seen, ["pending", "unknown", "pending", "accepted"]);
  stop();
  slot.drop();
  assert.equal(seen.length, 4, "no longer notified once unsubscribed");
  // Whether a held attempt still stands in the form's way.
  assert.equal(ui.attemptOpen({ state: "pending" }), true);
  assert.equal(ui.attemptOpen({ state: "unknown" }), true);
  assert.equal(ui.attemptOpen({ state: "accepted" }), false);
  assert.equal(ui.attemptOpen({ state: "refused" }), false);
  assert.equal(ui.attemptOpen(undefined), false);
});
