// A typed workflow's request form: the values, the body sent, and what a failure means.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/type-request.ts";
      export { responseError } from "../packages/workflow-studio-client/src/errors.ts";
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

const fields = [
  { name: "age_minutes", label: "Age in minutes", kind: "text", default: "10", choices: [] },
  {
    name: "severity",
    label: "Severity",
    kind: "choice",
    default: "normal",
    choices: [
      { value: "normal", label: "Normal" },
      { value: "critical", label: "Critical" },
    ],
  },
  { name: "amount", label: "Amount", kind: "decimal", default: "", choices: [] },
];

test("the form starts with each field's default", () => {
  assert.deepEqual(ui.formDefaults(fields), {
    age_minutes: "10",
    severity: "normal",
    amount: "",
  });
});

test("the body carries every field of the form, trimmed, and nothing else", () => {
  const body = ui.requestBody(
    fields,
    { age_minutes: " 12 ", severity: "critical", amount: "3.50", other: "x" },
    "key-0000001",
  );
  assert.deepEqual(body, {
    form: { age_minutes: "12", severity: "critical", amount: "3.50" },
    idempotency_key: "key-0000001",
  });
  // A field left empty is sent empty; the server decides whether the form allows it.
  assert.deepEqual(ui.requestBody(fields, {}, "key-0000001").form, {
    age_minutes: "",
    severity: "",
    amount: "",
  });
});

test("a body is read back into the form's values", () => {
  const values = { age_minutes: "12", severity: "critical", amount: "3.50" };
  assert.deepEqual(ui.valuesFromBody(fields, ui.requestBody(fields, values, "key-0000001")), values);
  assert.deepEqual(ui.valuesFromBody(fields, { form: { severity: "critical" } }), {
    age_minutes: "10",
    severity: "critical",
    amount: "",
  });
});

test("a request is prepared once, with a key the server accepts, and retried unchanged", async () => {
  const intent = ui.createTypeIntent("rel_1", fields, { age_minutes: "12" });
  assert.equal(intent.releaseId, "rel_1");
  assert.match(intent.body.idempotency_key, /^[A-Za-z0-9_-]{8,80}$/);
  const other = ui.createTypeIntent("rel_1", fields, { age_minutes: "12" });
  assert.notEqual(other.body.idempotency_key, intent.body.idempotency_key);
  const sent = [];
  const api = async (path, method, body) => {
    sent.push([path, method, body]);
    return { id: "run_1" };
  };
  await ui.submitTypeIntent(api, intent);
  await ui.submitTypeIntent(api, intent);
  assert.deepEqual(sent, [
    ["/releases/rel_1/requests", "POST", intent.body],
    ["/releases/rel_1/requests", "POST", intent.body],
  ]);
});

/** A failure as the Studio's request helper throws it. */
/** A failed send as the Studio's request helper throws it: the client's own error. */
const answered = (statusCode, code, message = "Server words.") => {
  const failure = ui.responseError(statusCode, code === undefined ? "unreadable" : { code, message }, false, new Set(), new Set());
  failure.message = message;
  return failure;
};

test("every definite refusal, a refused value included, offers a new request", () => {
  assert.deepEqual(ui.requestFailure(answered(422, "invalid_inputs")), {
    lost: false,
    startNew: true,
    message: "Use values allowed by the request form.",
  });
  for (const [status, code] of [
    [409, "release_inactive"],
    [409, "idempotency_conflict"],
    [403, "permission_denied"],
    [409, "rule_unapproved"],
    // The client counts this one as unknown, but on this route it means the type cannot be used.
    [422, "certified_type_unavailable"],
  ])
    assert.deepEqual(
      [ui.requestFailure(answered(status, code)).startNew, ui.requestFailure(answered(status, code)).lost],
      [true, false],
      code,
    );
  assert.equal(
    ui.requestFailure(answered(409, "release_inactive")).message,
    "This version is no longer active, so nothing was submitted. Start a new request to use the active version.",
  );
});

test("an answer the client cannot class as a refusal keeps the same request for a retry", () => {
  // A 409 whose body names no refusal: the client reports its outcome as unknown.
  const unreadable = answered(409, undefined);
  assert.equal(unreadable.outcome, "unknown");
  assert.deepEqual(ui.requestFailure(unreadable), {
    lost: true,
    startNew: false,
    message:
      "The request acknowledgement is unavailable. Retry the same request to recover its status.",
  });
  // A code the client does not know, answered with 409, is unknown as well.
  assert.equal(ui.requestFailure(answered(409, "something_new")).lost, true);
});

test("a new request after a refusal starts from the values that were refused", () => {
  const refused = ui.createTypeIntent("rel_1", fields, { age_minutes: "73", severity: "critical" });
  assert.deepEqual(ui.valuesForNewRequest(fields, refused, ui.formDefaults(fields)), {
    age_minutes: "73",
    severity: "critical",
    amount: "",
  });
  assert.deepEqual(ui.valuesForNewRequest(fields, null, { age_minutes: "5" }), { age_minutes: "5" });
});

test("an answer that never arrived keeps the same request for a retry", () => {
  for (const failure of [
    new Error("The response timed out."),
    new Error("Studio is unavailable."),
    answered(500, "service_unavailable"),
    "not an error",
  ])
    assert.deepEqual(ui.requestFailure(failure), {
      lost: true,
      startNew: false,
      message:
        "The request acknowledgement is unavailable. Retry the same request to recover its status.",
    });
});

test("only a request whose outcome is unknown is retried; a refused one is started anew", () => {
  // Nothing prepared, or values the form refused: the form is sent as a new request.
  assert.deepEqual(ui.requestActions(false, null), { submit: true, retry: false, startNew: false });
  // An unknown outcome: only the exact original, with its key, may be sent again.
  const lost = ui.requestFailure(new Error("Studio is unavailable."));
  assert.deepEqual(ui.requestActions(true, lost), { submit: false, retry: true, startNew: false });
  // A definite refusal of the prepared request: never sent again under its key.
  const refused = ui.requestFailure(answered(409, "release_inactive"));
  assert.deepEqual(ui.requestActions(true, refused), { submit: false, retry: false, startNew: true });
  // A prepared request not yet answered either way can be sent as prepared.
  assert.deepEqual(ui.requestActions(true, null), { submit: false, retry: true, startNew: false });
});

test("only an answer that is a run counts as accepted", () => {
  const run = { id: "run_1", status: "queued", release_id: "rel_1" };
  assert.equal(ui.acceptedRun(run), run);
  for (const answer of [null, undefined, "accepted", 202, [], {}, { id: 7, status: "queued" }, { id: "run_1" }, { status: "queued" }])
    assert.equal(ui.acceptedRun(answer), null, JSON.stringify(answer));
  for (const status of ["queued", "running", "recovering", "awaiting_review", "completed", "blocked", "rejected"])
    assert.ok(ui.acceptedRun({ id: "run_1", status }), status);
});

test("a run's status must be one the page knows, and its id a plain non-blank string", () => {
  for (const answer of [
    { id: "run_1", status: "accepted" },
    { id: "run_1", status: "" },
    { id: "run_1", status: "Queued" },
    { id: "   ", status: "queued" },
    { id: "", status: "queued" },
    { id: " run_1", status: "queued" },
    { id: "run_1\n", status: "queued" },
  ])
    assert.equal(ui.acceptedRun(answer), null, JSON.stringify(answer));
});

test("a refused retry leaves the request unknown, with the refusal's own words", () => {
  for (const [status, code, message] of [
    [403, "permission_denied", "This identity may not submit."],
    [409, "release_inactive", "Server words."],
    [409, "rule_unapproved", "A rule this workflow uses is not approved."],
    [422, "invalid_inputs", "Server words."],
    [422, "certified_type_unavailable", "Server words."],
  ]) {
    const failure = answered(status, code, message);
    // A first send refused is settled: a new request may be started.
    assert.deepEqual([ui.requestFailure(failure).startNew, ui.requestFailure(failure).lost], [true, false], code);
    // A retry refused is not: the first send may have been accepted before the refusal.
    const retried = ui.requestFailure(failure, true);
    assert.equal(retried.lost, true, code);
    assert.equal(retried.startNew, false, code);
    assert.equal(retried.message, ui.requestFailure(failure).message, code);
    assert.deepEqual(ui.requestActions(true, retried), { submit: false, retry: true, startNew: false }, code);
  }
  // An answer that never arrived reads the same for a retry as for a first send.
  assert.deepEqual(ui.requestFailure(new Error("Studio is unavailable."), true), ui.requestFailure(new Error("x")));
});

test("the values held for a request are the ones it sends", () => {
  assert.deepEqual(ui.askedValues(fields, { age_minutes: " 63 ", severity: "critical", amount: "" }), {
    age_minutes: "63",
    severity: "critical",
    amount: "",
  });
  const intent = ui.createTypeIntent("rel_1", fields, ui.askedValues(fields, { age_minutes: " 63 " }), "key-0000001");
  assert.deepEqual(ui.valuesFromBody(fields, intent.body), ui.askedValues(fields, { age_minutes: " 63 " }));
});

test("a lookup error is shown only while the request form is", () => {
  assert.equal(ui.showLookupError(true, false, "Unable."), "Unable.");
  assert.equal(ui.showLookupError(true, true, "Unable."), "", "not beside an accepted run");
  assert.equal(ui.showLookupError(false, false, "Unable."), "", "not without the right to request");
});

test("a choice is sent exactly as the type declares it, spaces included", () => {
  const spaced = [
    {
      name: "tier",
      label: "Tier",
      kind: "choice",
      default: " gold ",
      choices: [{ value: " gold ", label: "Gold" }],
    },
    { name: "note", label: "Note", kind: "text", default: "", choices: [] },
  ];
  assert.deepEqual(ui.requestBody(spaced, { tier: " gold ", note: " hi " }, "key-0000002").form, {
    tier: " gold ",
    note: "hi",
  });
  assert.deepEqual(ui.askedValues(spaced, { tier: " gold ", note: " hi " }), { tier: " gold ", note: "hi" });
});
