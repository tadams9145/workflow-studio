// The words a person reads for each refusal of a certified type route.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `export * from "./src/type-refusals.ts";`,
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

/** A failure as the Studio's request helper throws it. */
const failure = (code, message, detailCode) =>
  Object.assign(new Error(message), { code, detailCode, statusCode: 409 });

test("the code is read from the failure, including codes the client does not list", () => {
  assert.equal(ui.refusalCode(failure("workflow_exists", "x")), "workflow_exists");
  assert.equal(
    ui.refusalCode(failure("request_failed", "x", "type_cases_required")),
    "type_cases_required",
  );
  assert.equal(ui.refusalCode(failure("request_failed", "x")), null);
  assert.equal(ui.refusalCode(new Error("offline")), null);
  assert.equal(ui.refusalCode("text"), null);
  // A code that is not a plain identifier is not trusted.
  assert.equal(ui.refusalCode(failure("request_failed", "x", "<b>bad</b>")), null);
});

test("starting a workflow: each refusal is told beside the field it concerns", () => {
  const cases = [
    ["certified_type_unavailable", "type", "This workflow type is no longer offered. Choose another type."],
    ["workflow_exists", "id", "A workflow already uses this ID. Choose another ID."],
    ["workflow_mismatch", "id", "This type accepts only its own workflow ID."],
    ["invalid_variant", "optional", "This type does not accept that set of optional blocks. Choose another set."],
    ["permission_denied", null, "Your role cannot do this. The server checks current permissions."],
  ];
  for (const [code, field, words] of cases) {
    const told = ui.refusal(failure("request_failed", "Server words.", code));
    assert.deepEqual(told, { code, field, message: words }, code);
  }
});

test("cases, confirmation and submission refusals keep the server's details where it gives them", () => {
  const server = "Case “a” needs a valid request.";
  assert.deepEqual(ui.refusal(failure("request_failed", server, "type_invalid_cases")), {
    code: "type_invalid_cases",
    field: "cases",
    message: server,
  });
  assert.equal(
    ui.refusal(failure("request_failed", "Run the example cases. Read and confirm the summary.", "type_cases_required")).message,
    "This workflow cannot be submitted yet. Run the example cases. Read and confirm the summary.",
  );
  assert.equal(
    ui.refusal(failure("request_failed", "At least three cases must pass.", "type_cases_failing")).message,
    "The summary cannot be confirmed yet. At least three cases must pass.",
  );
  assert.equal(
    ui.refusal(failure("request_failed", "x", "type_results_changed")).message,
    "The case results changed. Read them again before confirming.",
  );
  assert.equal(
    ui.refusal(failure("request_failed", "x", "type_summary_changed")).message,
    "The summary changed. Read it again before confirming.",
  );
  assert.equal(
    ui.refusal(failure("draft_conflict", "x")).message,
    "The draft changed in another window. Reload it before working with cases.",
  );
  assert.equal(
    ui.refusal(failure("request_failed", "The rehearsal could not run (x).", "type_rehearsal_failed")).message,
    "The rehearsal could not run (x).",
  );
});

test("activation and request refusals are told in plain words", () => {
  const words = {
    type_evidence_unavailable:
      "This version has no case evidence, so it cannot be activated. Submit it again from the case panel.",
    independent_activator_required:
      "Another person must activate this version, because you wrote or submitted it.",
    idempotency_conflict:
      "This request was already sent with different values. Start a new request.",
    invalid_inputs: "Use values allowed by the request form.",
    release_inactive:
      "This version is no longer active, so nothing was submitted. Start a new request to use the active version.",
  };
  for (const [code, message] of Object.entries(words))
    assert.equal(ui.refusal(failure("request_failed", "Server words.", code)).message, message, code);
  assert.equal(ui.refusal(failure("invalid_inputs", "x")).field, "form");
});

test("an unknown refusal shows the server's words, and a failure without them a plain sentence", () => {
  assert.deepEqual(ui.refusal(failure("request_failed", "Something specific.", "new_code")), {
    code: "new_code",
    field: null,
    message: "Something specific.",
  });
  assert.deepEqual(ui.refusal(new Error("")), {
    code: null,
    field: null,
    message: "The request could not be completed.",
  });
});
