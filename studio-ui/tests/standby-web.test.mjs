import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents:
      'export * from "./src/common/standby-retry"; export { RequestGate } from "./src/request-gate";',
    resolveDir: root,
    loader: "ts",
  },
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  logLevel: "silent",
});
const { retryStandby, standbyWriteRefusal, RequestGate } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const refused = standbyWriteRefusal("POST", 503, {
  code: "not_writer",
  retry_after_seconds: 1,
});

test("a confirmed standby refusal repeats a write after the server's delay", async () => {
  const calls = [];
  const body = '{"idempotency_key":"synthetic-key","inputs":{"cost":1.0}}';
  const result = await retryStandby(
    async () => {
      calls.push(body);
      if (calls.length === 1) throw refused;
      return "accepted";
    },
    async (delay) => assert.equal(delay, 1000),
  );
  assert.equal(result, "accepted");
  assert.deepEqual(calls, [body, body]);
});

test("a transport failure after a standby refusal stops with the original error", async () => {
  const lost = new TypeError("Connection lost");
  let attempts = 0;
  await assert.rejects(
    retryStandby(
      async () => {
        if (++attempts === 1) throw refused;
        throw lost;
      },
      async () => {},
    ),
    (error) => error === lost,
  );
  assert.equal(attempts, 2);
});

test("retry needs an exact standby code, write method and valid wait", () => {
  for (const [method, status, body] of [
    ["GET", 503, { code: "not_writer", retry_after_seconds: 1 }],
    ["POST", 502, { code: "not_writer", retry_after_seconds: 1 }],
    ["POST", 503, { code: "evaluation_deadline", retry_after_seconds: 1 }],
    ["POST", 503, { code: "not_writer", retry_after_seconds: "1" }],
    ["POST", 503, { code: "not_writer", retry_after_seconds: 0 }],
    ["POST", 503, { code: "not_writer", retry_after_seconds: 61 }],
  ]) {
    assert.equal(
      standbyWriteRefusal(method, status, body)?.standbySeconds,
      undefined,
    );
  }
});

test("persistent standby refusals stop after a bounded number of writes", async () => {
  let attempts = 0;
  await assert.rejects(
    retryStandby(
      async () => {
        attempts++;
        throw refused;
      },
      async () => {},
    ),
    (error) => error === refused && error.outcome === "rejected",
  );
  assert.equal(attempts, 30);
});

test("a standby delay cannot start another write after the identity gate closes", async () => {
  const gate = new RequestGate();
  let attempts = 0;
  let finished = false;
  void retryStandby(
    () =>
      gate.pass(async () => {
        if (++attempts === 1) throw refused;
      }),
    async () => {
      gate.close();
    },
  ).then(() => {
    finished = true;
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(attempts, 1);
  assert.equal(finished, false);
});
