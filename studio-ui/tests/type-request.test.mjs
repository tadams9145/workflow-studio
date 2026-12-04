// A typed workflow's request form: the values, the body sent, and what a failure means.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `export * from "./src/type-request.ts";`,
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
const answered = (statusCode, code, message = "Server words.") =>
  Object.assign(new Error(message), { statusCode, code });

test("a refused value lets the requester change the form and send it again", () => {
  assert.deepEqual(ui.requestFailure(answered(422, "invalid_inputs")), {
    lost: false,
    editAgain: true,
    startNew: false,
    message: "Use values allowed by the request form.",
  });
});

test("a refusal of the prepared request offers a new one", () => {
  for (const code of ["release_inactive", "idempotency_conflict", "permission_denied"])
    assert.deepEqual(
      [ui.requestFailure(answered(409, code)).startNew, ui.requestFailure(answered(409, code)).lost],
      [true, false],
      code,
    );
  assert.equal(
    ui.requestFailure(answered(409, "release_inactive")).message,
    "This version is no longer active, so nothing was submitted. Start a new request to use the active version.",
  );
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
      editAgain: false,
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
