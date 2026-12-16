import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/pricing-admission.ts";
      export { requestStateWords } from "./src/pricing-v2.ts";
      export * from "./src/PricingV2Requests.tsx";
      export { responseError } from "../packages/workflow-studio-client/src/errors.ts";
      export { createElement as h } from "react";
      export { renderToStaticMarkup as render } from "react-dom/server.node";
    `,
    resolveDir: root,
    loader: "tsx",
  },
  absWorkingDir: root,
  tsconfig: root + "tsconfig.json",
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  loader: { ".css": "empty" },
  define: { "process.env.NODE_ENV": '"production"' },
  external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
  footer: { js: "//# sourceURL=pricing-request-recovery.js" },
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const offer = {
  workflow_id: "price-check",
  release_id: "rel_" + "b".repeat(24),
  release_digest: "c".repeat(64),
};
const source = "SYN-A12";
const receipt = { state: "being_admitted", reference: "adm-" + "e".repeat(32) };
const status = { ...offer, ...receipt, request_id: source };
test("only the source deadline explains a refused request", () => {
  const refusal = { ...status, state: "refused" };
  const expired = { ...refusal, code: "source_wait_expired" };
  assert.match(
    ui.requestStateWords(ui.readPricingRequests([expired])[0]),
    /wait for the pricing source expired/,
  );
  assert.equal(ui.requestStateWords(refusal), "not available");
  assert.throws(() =>
    ui.readPricingRequests([{ ...status, code: expired.code }]),
  );
  assert.throws(() =>
    ui.readPricingRequests([{ ...refusal, code: "private" }]),
  );
});
const admitted = {
  ...status,
  state: "admitted",
  run_id: "pr2-" + "d".repeat(32),
  existing: true,
  resubmission: 1,
  run_status: "in_review",
};
const approved = {
  ...admitted,
  run_status: "approved",
  packet_digest: "f".repeat(64),
};
const path = "/pricing-review/v2/requests";
const older = {
  ...approved,
  release_id: "rel_" + "a".repeat(24),
  release_digest: "1".repeat(64),
};

function store() {
  const values = new Map();
  return {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  };
}
function signedIn(storage = store()) {
  const book = new ui.PricingSubmission(storage);
  book.confirm("team", "requester", true);
  return book;
}
async function lost(book) {
  return book.submit(
    async () => {
      throw new Error("no acknowledgement");
    },
    offer,
    source,
  );
}
function historyRow(row) {
  const { reference, state, request_id, run_id, run_status, existing } = row;
  return { reference, state, request_id, run_id, run_status, existing };
}
function renderRecords(latest, check, requests) {
  return ui.render(
    ui.h(ui.PricingRequestRecords, {
      latest,
      check,
      requests,
      busy: false,
      message: "",
      act: () => {},
    }),
  );
}

test("a temporary permission loss hides the intent and rejects the late acknowledgement without losing its key", async () => {
  const storage = store();
  const book = signedIn(storage);
  const pending = Promise.withResolvers();
  const submit = book.submit(() => pending.promise, offer, source);
  const before = book.snapshot();
  book.confirm("team", "requester", false);
  pending.resolve(receipt);
  await submit;
  assert.equal(book.snapshot(), null);
  const paused = new ui.PricingSubmission(storage);
  paused.confirm("team", "requester", false);
  assert.equal(paused.snapshot(), null);
  let calls = 0;
  await paused.recover(async () => ++calls);
  await paused.retry(async () => ++calls);
  assert.equal(calls, 0);
  const restored = signedIn(storage);
  assert.deepEqual(restored.snapshot(), before);
  const paths = [];
  await restored.recover(async (...args) => {
    paths.push(args);
    return status;
  });
  assert.deepEqual(paths, [[path + "/by-key/" + before.key]]);
  assert.equal(restored.snapshot().reference, receipt.reference);
});

test("an identity change during a denial still clears the previous person's request", async () => {
  for (const [team, person] of [
    ["team", "someone-else"],
    ["another-team", "requester"],
  ]) {
    const storage = store();
    const book = signedIn(storage);
    await lost(book);
    book.confirm("team", "requester", false);
    book.confirm(team, person, false);
    assert.equal(book.snapshot(), null);
    assert.equal(signedIn(storage).snapshot(), null);
  }
});

test("a history row with the new reference does not prove that an earlier release approved this submission", async () => {
  const book = signedIn();
  await book.submit(async () => receipt, offer, source);
  const latest = book.snapshot();
  const rows = [historyRow(older)];
  const calls = [];
  const check = await book.check(async (...args) => {
    calls.push(args);
    return older;
  });
  assert.deepEqual(calls, [[path + "/" + receipt.reference + "/status"]]);
  assert.match(check.warning, /does not match.*release/i);
  assert.equal(check.status, undefined);
  for (const state of [
    undefined,
    check,
    await book.check(async () => {
      throw new Error("offline");
    }),
  ]) {
    const html = renderRecords(latest, state, rows);
    assert.doesNotMatch(html, /approved|Return reason/);
    assert.match(html, /Check request status/);
    assert.match(html, new RegExp(latest.reference));
  }
  assert.match(renderRecords(latest, check, rows), /does not match.*release/i);
  assert.equal(book.snapshot(), latest);
  const verified = await book.check(async () => approved);
  assert.match(
    renderRecords(latest, verified, rows),
    /Request SYN-A12: approved/,
  );
});

test("an unanswered send and a prior duplicate never inherit another reference’s result or reason", async () => {
  const book = signedIn();
  await lost(book);
  const earlier = { ...historyRow(approved), reason: "A different return" };
  const another = { ...earlier, reference: "adm-" + "3".repeat(32) };
  for (const latest of [book.snapshot(), null]) {
    const html = renderRecords(latest, undefined, [earlier, another]);
    assert.doesNotMatch(html, /approved|A different return/);
  }
  const checked = await book.check(async () => older);
  assert.match(checked.warning, /does not match.*release/i);
  assert.equal(book.snapshot().reference, undefined);
});

test("history distinguishes a new run from a duplicate and refuses to guess from incomplete rows", () => {
  const row = { ...historyRow(approved), existing: false };
  assert.match(
    renderRecords(null, undefined, ui.readPricingRequests([row])),
    /Request SYN-A12: approved/,
  );
  for (const existing of [undefined, "false", null, 0])
    assert.throws(() => ui.readPricingRequests([{ ...row, existing }]));
  const prior = renderRecords(
    null,
    undefined,
    ui.readPricingRequests([historyRow(approved)]),
  );
  assert.doesNotMatch(prior, /approved/);
  assert.match(prior, /matched an existing request/);
});

test("recover and give-up reject partial, overbroad, malformed and changed status documents", async () => {
  const partial = (field, value = approved) => {
    const item = { ...value };
    delete item[field];
    return item;
  };
  const malformed = [
    ...[
      "existing",
      "run_id",
      "run_status",
      "resubmission",
      "packet_digest",
      "request_id",
      "release_id",
      "workflow_id",
      "reference",
      "release_digest",
    ].map((key) => partial(key)),
    { ...approved, request_id: "other" },
    { ...approved, run_id: "bad" },
    { ...approved, run_status: "retained" },
    { ...approved, existing: "yes" },
    { ...approved, resubmission: -1 },
    { ...approved, resubmission: 0.75 },
    { ...approved, resubmission: 2 ** 53 },
    { ...approved, packet_digest: "bad" },
    { ...approved, reason: "not returned" },
    { ...admitted, packet_digest: approved.packet_digest },
    { ...status, existing: false },
    { ...status, state: "refused" },
    { ...status, state: "refused", code: "private" },
    { state: "abandoned", other: "extra" },
    { state: "unrecorded", extra: 1 },
    null,
  ];
  for (const close of [false, true]) {
    for (const reply of malformed) {
      const book = signedIn();
      await lost(book);
      const latest = book.snapshot();
      const message = await book.recover(async () => reply, close);
      assert.match(message, /Keep the same key/, JSON.stringify(reply));
      assert.equal(book.snapshot(), latest);
    }
  }
  const book = signedIn();
  await lost(book);
  const latest = book.snapshot();
  const outcome = await book.recover(
    async () => ({ state: "unrecorded" }),
    true,
  );
  assert.notEqual(outcome, ui.unusedKey);
  assert.equal(book.snapshot(), latest);
});

test("only the matched return can display its reason", async () => {
  const book = signedIn();
  await book.submit(async () => receipt, offer, source);
  const returned = { ...admitted, run_status: "returned" };
  const latest = book.snapshot();
  const check = await book.check(async () => returned);
  const row = { ...historyRow(returned), reason: "Use the guideline price" };
  const content = renderRecords(latest, check, [row]);
  assert.match(content, /Request SYN-A12: returned/);
  assert.match(content, /Return reason: Use the guideline price/);
  for (const bad of [
    { run_id: "pr2-" + "0".repeat(32) },
    { request_id: "unrelated" },
    { run_status: "approved" },
  ]) {
    assert.doesNotMatch(
      renderRecords(latest, check, [{ ...row, ...bad }]),
      /Use the guideline price/,
    );
  }
});

test("a late status from an older request or identity cannot set the new status", async () => {
  const book = signedIn();
  await book.submit(async () => receipt, offer, source);
  for (const invalidation of ["request", "session"]) {
    const deferred = Promise.withResolvers();
    const reading = book.check(() => deferred.promise);
    if (invalidation === "request")
      await book.submit(
        async () => ({ ...receipt, reference: "adm-" + "1".repeat(32) }),
        offer,
        "SYN-B",
      );
    else book.disconnect();
    deferred.resolve(approved);
    assert.equal(await reading, undefined);
  }
});

test("a malformed acknowledgement never frees the form", async () => {
  const book = signedIn();
  await book.submit(
    async () => ({ ...receipt, unexpected: true }),
    offer,
    source,
  );
  assert.equal(book.snapshot().reference, undefined);
});

test("a first release refusal frees the form while the same response to a retry preserves uncertainty", async () => {
  const refuse = async (route, method) => {
    assert.equal(route, path);
    assert.equal(method, "POST");
    throw ui.responseError(
      409,
      { code: "pricing_release_mismatch" },
      false,
      new Set(),
      new Set(),
      route,
    );
  };
  const book = signedIn();
  await book.submit(refuse, offer, source);
  assert.equal(book.snapshot(), null);
  await lost(book);
  const pending = book.snapshot();
  await book.retry(refuse);
  assert.equal(book.snapshot(), pending);
});

test("a response without a confirmed refusal keeps the original request through reload", async () => {
  const storage = store();
  const book = signedIn(storage);
  await book.submit(
    async (route) => {
      throw ui.responseError(
        409,
        { code: "unknown_reason" },
        false,
        new Set(),
        new Set(),
        route,
      );
    },
    offer,
    source,
  );
  assert.ok(book.snapshot()?.key);
  assert.deepEqual(signedIn(storage).snapshot(), book.snapshot());
});
