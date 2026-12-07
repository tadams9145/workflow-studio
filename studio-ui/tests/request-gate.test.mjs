// The page's one request gate: once an identity switch begins, nothing but the switch is sent.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: { contents: `export * from "./src/request-gate.ts";`, resolveDir: root, loader: "ts" },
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

/** Whether a promise has settled within a few turns of the event loop. */
const settles = async (promise) => {
  let done = false;
  promise.then(
    () => (done = true),
    () => (done = true),
  );
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setTimeout(resolve, 0));
  return done;
};

test("before a switch begins, every request is sent", async () => {
  const gate = new ui.RequestGate();
  const sent = [];
  assert.equal(await gate.pass(async () => (sent.push("GET /runs"), "runs")), "runs");
  assert.deepEqual(sent, ["GET /runs"]);
  assert.equal(gate.closed, false);
});

test("once a switch begins, nothing is sent, and no caller hears back", async () => {
  const gate = new ui.RequestGate();
  const sent = [];
  gate.close();
  for (const name of ["GET /runs/run_1", "POST /releases/rel_1/requests", "POST /logic/validate"]) {
    const answer = gate.pass(async () => sent.push(name));
    // The caller neither succeeds nor fails, so it writes nothing; the reload ends it.
    assert.equal(await settles(answer), false, name);
  }
  assert.deepEqual(sent, []);
  assert.equal(gate.closed, true);
});

test("the switch request itself passes the closed gate", async () => {
  const gate = new ui.RequestGate();
  gate.close();
  const sent = [];
  assert.equal(await gate.exempt(async () => (sent.push("POST /session/identity"), "switched")), "switched");
  assert.deepEqual(sent, ["POST /session/identity"]);
  // Closing again changes nothing.
  gate.close();
  assert.equal(gate.closed, true);
});

test("the refusal of a switch is carried across the reload once, in the address only", () => {
  const url = "http://127.0.0.1:1/?identity=refused#/reviews";
  const read = ui.readSwitchOutcome(url);
  assert.deepEqual(read, { refused: true, address: "http://127.0.0.1:1/#/reviews" });
  assert.deepEqual(ui.readSwitchOutcome("http://127.0.0.1:1/?x=1#/runs"), {
    refused: false,
    address: "http://127.0.0.1:1/?x=1#/runs",
  });
  assert.equal(ui.addressAfterSwitch("http://127.0.0.1:1/#/workflows/a", true), "http://127.0.0.1:1/?identity=refused#/reviews");
  assert.equal(ui.addressAfterSwitch("http://127.0.0.1:1/?identity=refused#/runs", false), "http://127.0.0.1:1/#/reviews");
});
