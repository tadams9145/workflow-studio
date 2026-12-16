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
    contents: `
      export * from "./src/held-work.ts";
      export { findActiveRelease } from "./src/active-release.ts";
    `,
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
  assert.equal(memory.slot("lab:requester", "request:other-workflow").get(), undefined);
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

test("unrun case edits are given back only to their own revision, and never dropped by another", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:analyst", "cases:ticket-desk");
  const cases = [{ name: "a" }];
  ui.holdCaseEdits(slot, 2, cases);
  assert.equal(ui.heldCaseEdits(slot, 2), cases);
  // A late read for another revision neither sees nor drops them.
  assert.equal(ui.heldCaseEdits(slot, 1), undefined);
  assert.equal(ui.heldCaseEdits(slot, 3), undefined);
  assert.equal(ui.heldCaseEdits(slot, 2), cases);
  // A release from another revision's rehearsal does not drop them either.
  assert.equal(ui.releaseCaseEdits(slot, ui.caseEditGeneration(slot), 1), false);
  assert.equal(ui.heldCaseEdits(slot, 2), cases);
  // Edits made to a newer revision take the place of the older ones.
  ui.holdCaseEdits(slot, 3, [{ name: "b" }]);
  assert.equal(ui.heldCaseEdits(slot, 2), undefined);
  assert.deepEqual(ui.heldCaseEdits(slot, 3), [{ name: "b" }]);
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

test("a request attempt exists from the moment Submit is pressed, and moves only forward", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:requester", "request:ticket-desk");
  const seen = [];
  const stop = slot.subscribe(() => seen.push(slot.get()?.state ?? "none"));
  const values = { age_minutes: "12" };
  const first = ui.startAttempt(slot, values, "key-1");
  assert.deepEqual(slot.get(), { id: first, values, key: "key-1", intent: null, state: "preparing" });
  assert.equal(ui.holdsAttempt(slot, first), true);
  // While one is open, no other may start.
  assert.equal(ui.startAttempt(slot, values, "key-2"), null);
  // An answer cannot settle a request that was never sent.
  assert.equal(ui.settleAttempt(slot, first, { state: "accepted", run: { id: "run_x" } }), false);
  assert.equal(ui.retryAttempt(slot), null);
  const intent = { releaseId: "rel_1", body: { form: values, idempotency_key: "key-1" } };
  assert.equal(ui.prepareAttempt(slot, first + 100, intent), false, "another attempt's preparation");
  assert.equal(ui.prepareAttempt(slot, first, intent), true);
  assert.equal(slot.get().state, "pending");
  assert.equal(ui.prepareAttempt(slot, first, intent), false, "prepared only once");
  assert.equal(ui.endAttempt(slot, first, "Nothing sent."), false, "a sent request cannot end unsent");
  assert.equal(ui.retryAttempt(slot), null, "no retry while pending");
  assert.equal(ui.settleAttempt(slot, first + 100, { state: "unknown", message: "Lost." }), false);
  assert.equal(ui.settleAttempt(slot, first, { state: "unknown", message: "Lost." }), true);
  assert.equal(ui.settleAttempt(slot, first, { state: "accepted", run: {} }), false, "settled once");
  assert.equal(ui.startAttempt(slot, values, "key-3"), null, "still open while unknown");
  // A retry is a new send of the same request, with the same key.
  const retry = ui.retryAttempt(slot);
  assert.notEqual(retry, first);
  assert.deepEqual([slot.get().state, slot.get().intent, slot.get().key], ["pending", intent, "key-1"]);
  assert.equal(ui.holdsAttempt(slot, first), false);
  assert.equal(ui.settleAttempt(slot, first, { state: "accepted", run: { id: "run_old" } }), false);
  assert.equal(ui.settleAttempt(slot, retry, { state: "accepted", run: { id: "run_1" } }), true);
  assert.deepEqual(slot.get().run, { id: "run_1" });
  assert.deepEqual(seen, ["preparing", "pending", "unknown", "pending", "accepted"]);
  stop();
  slot.drop();
  assert.equal(seen.length, 5, "no longer notified once unsubscribed");
  // Accepted or refused is not open: a new attempt may start.
  const next = ui.startAttempt(slot, values, "key-4");
  assert.equal(slot.get().state, "preparing");
  // A lookup that finds nothing ends the attempt with nothing sent; the form is free again.
  assert.equal(ui.endAttempt(slot, next, "No version is active, so nothing was submitted."), true);
  assert.equal(slot.get().state, "ended");
  assert.equal(ui.attemptOpen(slot.get()), false);
  // A prepared request that is sent again after a refusal starts straight as pending.
  slot.drop();
  const again = ui.startAttempt(slot, values, "key-1", intent);
  assert.deepEqual([slot.get().state, slot.get().intent], ["pending", intent]);
  assert.equal(ui.holdsAttempt(slot, again), true);
  for (const state of ["preparing", "pending", "unknown"])
    assert.equal(ui.attemptOpen({ state }), true, state);
  for (const state of ["accepted", "refused", "ended", undefined])
    assert.equal(ui.attemptOpen(state && { state }), false, String(state));
});

test("after a sign-out or another sign-in, an attempt's continuations change nothing", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:requester", "request:ticket-desk");
  const intent = { releaseId: "rel_1", body: { form: {}, idempotency_key: "key-1" } };
  const id = ui.startAttempt(slot, {}, "key-1");
  memory.slot("lab:reviewer", "request:ticket-desk");
  assert.equal(ui.holdsAttempt(slot, id), false);
  assert.equal(ui.prepareAttempt(slot, id, intent), false);
  assert.equal(ui.endAttempt(slot, id, "x"), false);
  assert.equal(ui.settleAttempt(slot, id, { state: "accepted", run: {} }), false);
  // The same person signing back in finds nothing held from before.
  memory.signOut();
  const again = memory.slot("lab:requester", "request:ticket-desk");
  assert.equal(again.get(), undefined);
  assert.equal(ui.holdsAttempt(again, id), false);
  assert.equal(slot.isCurrent(), false);
  assert.equal(again.isCurrent(), true);
});

test("only the action that owns the current edit generation may clear held edits", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:analyst", "cases:ticket-desk");
  ui.holdCaseEdits(slot, 2, [{ name: "age 81" }]);
  const started = ui.caseEditGeneration(slot);
  // The person returns and edits again before the earlier rehearsal answers.
  ui.holdCaseEdits(slot, 2, [{ name: "age 85" }]);
  assert.notEqual(ui.caseEditGeneration(slot), started);
  assert.equal(ui.releaseCaseEdits(slot, started), false);
  assert.deepEqual(ui.heldCaseEdits(slot, 2), [{ name: "age 85" }]);
  // The action that started from the current generation may clear it.
  assert.equal(ui.releaseCaseEdits(slot, ui.caseEditGeneration(slot)), true);
  assert.equal(ui.heldCaseEdits(slot, 2), undefined);
  // With nothing held, there is nothing to clear.
  assert.equal(ui.caseEditGeneration(slot), undefined);
  assert.equal(ui.releaseCaseEdits(slot, undefined), false);
});

test("an edit generation never repeats, so a rehearsal from before a release cannot clear a later edit", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:analyst", "cases:ticket-desk");
  ui.holdCaseEdits(slot, 2, [{ name: "first" }]);
  const old = ui.caseEditGeneration(slot);
  // A second rehearsal releases the edits it ran; the slot is then empty.
  assert.equal(ui.releaseCaseEdits(slot, old), true);
  // A new edit is held, and the first rehearsal answers late.
  ui.holdCaseEdits(slot, 2, [{ name: "newest" }]);
  assert.notEqual(ui.caseEditGeneration(slot), old);
  assert.equal(ui.releaseCaseEdits(slot, old), false);
  assert.deepEqual(ui.heldCaseEdits(slot, 2), [{ name: "newest" }]);
  // Nor in another slot, or after signing in again.
  const other = memory.slot("lab:analyst", "cases:other");
  ui.holdCaseEdits(other, 1, []);
  assert.notEqual(ui.caseEditGeneration(other), old);
  memory.signOut();
  const again = memory.slot("lab:analyst", "cases:ticket-desk");
  ui.holdCaseEdits(again, 2, []);
  assert.notEqual(ui.caseEditGeneration(again), old);
});

/** A request function that records every request it is asked to send. */
const recorder = (answers = {}) => {
  const sent = [];
  const send = async (path, method = "GET") => {
    sent.push(`${method} ${path}`);
    if (path in answers) return typeof answers[path] === "function" ? answers[path]() : answers[path];
    return {};
  };
  return { sent, send };
};

test("a chain of reads started in one sign-in sends nothing once another has begun", async () => {
  const memory = new ui.HeldWork();
  memory.slot("lab:requester", "request:ticket-desk");
  const { sent, send } = recorder();
  const chain = memory.ticket(send);
  assert.equal(chain.holds(), true);
  await chain.api("/releases");
  // Another person signs in: the chain's next request is not sent.
  memory.signOut();
  memory.slot("lab:developer", "request:ticket-desk");
  assert.equal(chain.holds(), false);
  await assert.rejects(chain.api("/releases/rel_1/governance"), ui.SendStopped);
  // Nor once the first person signs back in: the chain belongs to the earlier sign-in.
  memory.signOut();
  memory.slot("lab:requester", "request:ticket-desk");
  await assert.rejects(chain.api("/releases/rel_1/governance"), ui.SendStopped);
  assert.deepEqual(sent, ["GET /releases"]);
});

test("the active version lookup stops between its reads when the sign-in changes", async () => {
  const memory = new ui.HeldWork();
  memory.slot("lab:requester", "request:ticket-desk");
  let release;
  const held = new Promise((resolve) => (release = resolve));
  const { sent, send } = recorder({
    // Listed without a status, so each version's governance is read next.
    "/releases": () => held.then(() => [{ id: "rel_1", workflow_id: "ticket-desk", version: 1 }]),
    "/releases/rel_1/governance": { status: "active" },
  });
  const chain = memory.ticket(send);
  const lookup = ui.findActiveRelease(chain.api, "ticket-desk");
  memory.signOut();
  memory.slot("lab:developer", "request:ticket-desk");
  release();
  // The governance read was refused before it was sent, so the version is passed over.
  assert.equal(await lookup, null);
  assert.deepEqual(sent, ["GET /releases"]);
});


test("before a switch, an open request, a rehearsal in flight and unrun edits are held", async () => {
  const memory = new ui.HeldWork();
  const who = "lab:requester";
  assert.deepEqual(memory.holding(), { waiting: false, answered: false, edits: false });
  assert.equal(ui.heldBeforeSwitch(memory.holding()), "");
  // From the moment Submit is pressed, before the version is looked up.
  const request = memory.slot(who, ui.requestSlot("ticket-desk"));
  const id = ui.startAttempt(request, { age: "12" }, "key-1");
  assert.deepEqual(memory.holding(), { waiting: true, answered: false, edits: false });
  ui.prepareAttempt(request, id, { releaseId: "rel_1" });
  assert.deepEqual(memory.holding(), { waiting: true, answered: false, edits: false });
  ui.settleAttempt(request, id, { state: "unknown", message: "Lost." });
  assert.deepEqual(memory.holding(), { waiting: true, answered: false, edits: false });
  // Answered while its form was closed: held until a form has shown the answer.
  const accepted = ui.retryAttempt(request);
  ui.settleAttempt(request, accepted, { state: "accepted", run: { id: "run_1" } });
  assert.equal(request.get().seen, false);
  assert.deepEqual(memory.holding(), { waiting: false, answered: true, edits: false });
  // Seen on its form: still held, so it is shown again, but no longer in a switch's way.
  assert.equal(ui.markSeen(request, accepted), true);
  assert.equal(request.get().state, "accepted");
  assert.equal(request.get().seen, true);
  assert.deepEqual(memory.holding(), { waiting: false, answered: false, edits: false });
  // Only the attempt held, and only an acceptance, is marked.
  assert.equal(ui.markSeen(request, accepted + 1), false);
  for (const state of ["refused", "ended"]) {
    request.hold({ id: 99, values: {}, key: "k", intent: null, state, message: "m" });
    assert.deepEqual(memory.holding(), { waiting: false, answered: true, edits: false }, state);
  }
  // Shown by its form, which drops it.
  request.drop();
  assert.deepEqual(memory.holding(), { waiting: false, answered: false, edits: false });
  // Unrun case edits.
  const cases = memory.slot(who, ui.casesSlot("ticket-desk"));
  ui.holdCaseEdits(cases, 2, [{ name: "a" }]);
  assert.deepEqual(memory.holding(), { waiting: false, answered: false, edits: true });
  cases.drop();
  // A rehearsal in flight, held until it is answered, either way.
  let answer;
  const rehearsal = cases.during(new Promise((resolve, reject) => (answer = { resolve, reject })));
  assert.deepEqual(memory.holding(), { waiting: true, answered: false, edits: false });
  answer.resolve("ran");
  assert.equal(await rehearsal, "ran");
  assert.deepEqual(memory.holding(), { waiting: false, answered: false, edits: false });
  const refused = cases.during(Promise.reject(new Error("refused")));
  assert.deepEqual(memory.holding(), { waiting: true, answered: false, edits: false });
  await assert.rejects(refused);
  assert.deepEqual(memory.holding(), { waiting: false, answered: false, edits: false });
});

test("what a person is told when a switch cannot begin", () => {
  assert.equal(
    ui.heldBeforeSwitch({ waiting: true, answered: false, edits: false }),
    "A request or case run you started has no answer yet. Wait for its answer, or retry the request, before you switch. If no answer ever comes, reload the page and check run history before you send the request again.",
  );
  assert.equal(
    ui.heldBeforeSwitch({ waiting: false, answered: true, edits: false }),
    "A request you sent has an answer you have not seen. Close this dialog and open its request form before you switch. If you cannot open it, reload the page and check run history.",
  );
  assert.equal(
    ui.heldBeforeSwitch({ waiting: false, answered: false, edits: true }),
    "Your example case changes have not been run. Run or discard them before you switch.",
  );
  assert.equal(
    ui.heldBeforeSwitch({ waiting: true, answered: false, edits: true }),
    "A request or case run you started has no answer yet. Wait for its answer, or retry the request, before you switch. If no answer ever comes, reload the page and check run history before you send the request again. Your example case changes have not been run. Run or discard them before you switch.",
  );
});

test("work held for an identity that has left is not counted", () => {
  const memory = new ui.HeldWork();
  ui.holdCaseEdits(memory.slot("lab:analyst", ui.casesSlot("ticket-desk")), 1, []);
  memory.slot("lab:developer", ui.casesSlot("ticket-desk"));
  assert.deepEqual(memory.holding(), { waiting: false, answered: false, edits: false });
});

test("a form takes a refusal or an end out of held work only while nothing covers the page", () => {
  const base = { id: 1, values: {}, key: "k", intent: null };
  for (const settled of [
    { ...base, state: "refused", message: "m", failure: {} },
    { ...base, state: "ended", message: "m" },
  ]) {
    assert.equal(ui.takesAnswer(settled, false), true, settled.state);
    // Behind a dialog it stays held, so it is never swallowed unseen.
    assert.equal(ui.takesAnswer(settled, true), false, settled.state);
  }
  // An acceptance is never taken: it stays held until a new request is started.
  for (const covered of [false, true])
    assert.equal(ui.takesAnswer({ ...base, state: "accepted", run: { id: "run_1" }, seen: true }, covered), false);
  for (const open of [
    { ...base, state: "preparing" },
    { ...base, state: "pending" },
    { ...base, state: "unknown", message: "m" },
    undefined,
  ])
    assert.equal(ui.takesAnswer(open, false), false, open?.state ?? "nothing");
});

test("an acceptance is let go only when a new request is started from it", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:requester", ui.requestSlot("ticket-desk"));
  const id = ui.startAttempt(slot, { age: "1" }, "key-1", { releaseId: "rel_1" });
  ui.settleAttempt(slot, id, { state: "accepted", run: { id: "run_1", status: "queued" } });
  // Not while it is unseen, and not for any other attempt.
  assert.equal(ui.startNewFrom(slot, id), false);
  ui.markSeen(slot, id);
  assert.equal(ui.startNewFrom(slot, id + 1), false);
  assert.equal(slot.get().state, "accepted");
  assert.equal(ui.startNewFrom(slot, id), true);
  assert.equal(slot.get(), undefined);
});

test("edits held for an earlier revision are carried to the newer one as new edits", () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:analyst", ui.casesSlot("ticket-desk"));
  const edited = [{ name: "a", form: { age_minutes: "86" } }];
  ui.holdCaseEdits(slot, 2, edited);
  const before = ui.caseEditGeneration(slot);
  // Read for revision 3: the edits are now held for it, under a new generation.
  assert.deepEqual(ui.carryCaseEdits(slot, 3), edited);
  assert.equal(slot.get().revision, 3);
  assert.notEqual(ui.caseEditGeneration(slot), before);
  // An action started from the earlier generation cannot clear them.
  assert.equal(ui.releaseCaseEdits(slot, before, 2), false);
  assert.deepEqual(ui.heldCaseEdits(slot, 3), edited);
  assert.deepEqual(memory.holding(), { waiting: false, answered: false, edits: true });
  // A read for the same revision gives them back unchanged; one for an earlier revision gets
  // nothing and leaves them alone.
  const now = ui.caseEditGeneration(slot);
  assert.deepEqual(ui.carryCaseEdits(slot, 3), edited);
  assert.equal(ui.caseEditGeneration(slot), now);
  assert.equal(ui.carryCaseEdits(slot, 2), undefined);
  assert.equal(slot.get().revision, 3);
  // Nothing held: nothing to carry.
  slot.drop();
  assert.equal(ui.carryCaseEdits(slot, 4), undefined);
});

test("a slot tells its subscribers when work starts and stops being in flight", async () => {
  const memory = new ui.HeldWork();
  const slot = memory.slot("lab:analyst", ui.casesSlot("ticket-desk"));
  const other = memory.slot("lab:analyst", ui.casesSlot("other-desk"));
  const seen = [];
  const stop = slot.subscribe(() => seen.push(slot.running()));
  assert.equal(slot.running(), 0);
  let answer;
  const first = slot.during(new Promise((resolve) => (answer = resolve)));
  await Promise.resolve();
  assert.equal(slot.running(), 1);
  assert.equal(other.running(), 0, "counted for its own workflow only");
  const second = slot.during(Promise.reject(new Error("refused")));
  assert.equal(slot.running(), 2);
  await assert.rejects(second);
  assert.equal(slot.running(), 1);
  answer("ran");
  await first;
  assert.equal(slot.running(), 0);
  assert.deepEqual(seen.filter((count, index) => count !== seen[index - 1]), [1, 2, 1, 0]);
  stop();
});

/** A stand-in for the tab's session storage. */
const fakeStorage = () => {
  const items = new Map();
  return {
    items,
    getItem: (name) => (items.has(name) ? items.get(name) : null),
    setItem: (name, value) => items.set(name, String(value)),
    removeItem: (name) => items.delete(name),
  };
};

test("BU-13: a sent request with no answer survives a reload, with its key, as unknown", () => {
  const storage = fakeStorage();
  const before = new ui.HeldWork(ui.sessionRequestStore(storage));
  const slot = before.slot("lab:requester", "request:ticket-desk");
  const intent = { releaseId: "rel_1", body: { form: { age: "12" }, idempotency_key: "key-1" } };
  const id = ui.startAttempt(slot, { age: "12" }, "key-1");
  // While the version is looked up nothing has been sent, so nothing is kept.
  assert.equal(storage.items.size, 0);
  ui.prepareAttempt(slot, id, intent);
  assert.equal(storage.items.size, 1);
  // The page is reloaded: a new page holds nothing in memory, and finds the request again.
  const after = new ui.HeldWork(ui.sessionRequestStore(storage));
  const recovered = after.slot("lab:requester", "request:ticket-desk").get();
  assert.equal(recovered.state, "unknown");
  assert.equal(recovered.message, ui.RECOVERED_REQUEST);
  assert.equal(recovered.key, "key-1");
  assert.deepEqual(recovered.intent, intent);
  assert.deepEqual(recovered.values, { age: "12" });
  // It is in a switch's way, and only the same request may be sent again.
  assert.equal(after.holding().waiting, true);
  const retried = ui.retryAttempt(after.slot("lab:requester", "request:ticket-desk"));
  assert.ok(retried);
  assert.deepEqual(after.slot("lab:requester", "request:ticket-desk").get().intent, intent);
});

test("BU-13: an answered request is no longer kept, and another identity never sees one", () => {
  const storage = fakeStorage();
  const work = new ui.HeldWork(ui.sessionRequestStore(storage));
  const slot = work.slot("lab:requester", "request:ticket-desk");
  const intent = { releaseId: "rel_1", body: { form: {}, idempotency_key: "key-2" } };
  const id = ui.startAttempt(slot, {}, "key-2", intent);
  assert.equal(storage.items.size, 1);
  // Another identity, in another page of the same tab, finds nothing of the requester's.
  const other = new ui.HeldWork(ui.sessionRequestStore(storage));
  assert.equal(other.slot("lab:analyst", "request:ticket-desk").get(), undefined);
  ui.settleAttempt(slot, id, { state: "accepted", run: { id: "run_1" } });
  assert.equal(storage.items.size, 0);
  const reloaded = new ui.HeldWork(ui.sessionRequestStore(storage));
  assert.equal(reloaded.slot("lab:requester", "request:ticket-desk").get(), undefined);
});

test("BU-13: a refusal or an unknown answer is kept as the request it was; storage that fails keeps nothing", () => {
  const storage = fakeStorage();
  const work = new ui.HeldWork(ui.sessionRequestStore(storage));
  const slot = work.slot("lab:requester", "request:ticket-desk");
  const intent = { releaseId: "rel_1", body: { form: {}, idempotency_key: "key-3" } };
  const id = ui.startAttempt(slot, {}, "key-3", intent);
  ui.settleAttempt(slot, id, { state: "unknown", message: "Lost." });
  assert.equal(storage.items.size, 1);
  ui.settleAttempt(slot, ui.retryAttempt(slot), { state: "refused", message: "No.", failure: {} });
  assert.equal(storage.items.size, 0);
  // Storage that throws, as in a private window, breaks nothing.
  const broken = {
    getItem: () => {
      throw new Error("denied");
    },
    setItem: () => {
      throw new Error("denied");
    },
    removeItem: () => {
      throw new Error("denied");
    },
  };
  const plain = new ui.HeldWork(ui.sessionRequestStore(broken));
  const held = plain.slot("lab:requester", "request:ticket-desk");
  ui.startAttempt(held, {}, "key-4", intent);
  assert.equal(held.get().state, "pending");
  // What storage holds that is not a request, or is not well formed, is not recovered.
  storage.setItem(
    "workflow-studio.unanswered-requests.v1",
    JSON.stringify({ "lab:requester": { "cases:ticket-desk": { key: "k", intent: {} }, "request:x": { key: "" } } }),
  );
  const strange = new ui.HeldWork(ui.sessionRequestStore(storage));
  assert.equal(strange.slot("lab:requester", "cases:ticket-desk").get(), undefined);
  assert.equal(strange.slot("lab:requester", "request:x").get(), undefined);
  storage.setItem("workflow-studio.unanswered-requests.v1", "not json");
  assert.equal(new ui.HeldWork(ui.sessionRequestStore(storage)).slot("lab:requester", "request:x").get(), undefined);
});

test("a confirmation or a submission in flight is in a switch's way, as a case run is", async () => {
  const work = new ui.HeldWork();
  const slot = work.slot("lab:analyst", "cases:ticket-desk");
  let finish;
  const confirming = slot.acting(new Promise((resolve) => (finish = resolve)));
  assert.equal(work.holding().waiting, true);
  // It is not counted as a rehearsal running for the panel.
  assert.equal(slot.running(), 0);
  finish();
  await confirming;
  assert.equal(work.holding().waiting, false);
});
