// The words a person reads for each refusal of a certified type route.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/type-refusals.ts";
      export { requestFailure } from "./src/type-request.ts";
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

/** A failure carrying the code the client's error gives (the second code, when given). */
const failure = (code, message, given) =>
  Object.assign(new Error(message), { code: given ?? code, statusCode: 409 });

test("the code is the one the client's error carries", () => {
  assert.equal(ui.refusalCode(failure("workflow_exists", "x")), "workflow_exists");
  assert.equal(ui.refusalCode(failure("request_failed", "x")), null);
  assert.equal(ui.refusalCode(new Error("offline")), null);
  assert.equal(ui.refusalCode("text"), null);
  // A code that is not a plain identifier is not trusted.
  assert.equal(ui.refusalCode(failure("request_failed", "x", "<b>bad</b>")), null);
});

test("starting a workflow: each refusal is told beside the field it concerns", () => {
  const cases = [
    ["certified_type_unavailable", "type", "This workflow type is no longer offered here, so it cannot be used."],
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

/**
 * A refusal as the Studio's request helper throws it: the client's own error for the status
 * and body, with the server's message, and nothing else.
 */
const answered = (status, code, message = "Server words.", write = true) => {
  const failure = ui.responseError(status, { code, message }, !write, new Set(), new Set());
  failure.message = message;
  return failure;
};

test("every code in the table is read from the client's own error", () => {
  const table = {
    certified_type_unavailable: [422, "This workflow type is no longer offered here, so it cannot be used."],
    workflow_exists: [409, "A workflow already uses this ID. Choose another ID."],
    workflow_mismatch: [422, "This type accepts only its own workflow ID."],
    invalid_variant: [422, "This type does not accept that set of optional blocks. Choose another set."],
    permission_denied: [403, "Your role cannot do this. The server checks current permissions."],
    draft_conflict: [409, "The draft changed in another window. Reload it before working with cases."],
    type_results_changed: [409, "The case results changed. Read them again before confirming."],
    type_summary_changed: [409, "The summary changed. Read it again before confirming."],
    type_cases_failing: [409, "The summary cannot be confirmed yet. Server words."],
    type_cases_required: [409, "This workflow cannot be submitted yet. Server words."],
    type_evidence_unavailable: [404, "This version has no case evidence, so it cannot be activated. Submit it again from the case panel."],
    independent_activator_required: [403, "Another person must activate this version, because you wrote or submitted it."],
    idempotency_conflict: [409, "This request was already sent with different values. Start a new request."],
    invalid_inputs: [422, "Use values allowed by the request form."],
    release_inactive: [409, "This version is no longer active, so nothing was submitted. Start a new request to use the active version."],
    type_invalid_cases: [422, "Server words."],
    type_rehearsal_failed: [409, "Server words."],
  };
  for (const [code, [status, words]] of Object.entries(table)) {
    const told = ui.refusal(answered(status, code));
    assert.equal(told.code, code, code);
    assert.equal(told.message, words, code);
  }
});

test("a code the client does not list is not guessed from the body", () => {
  const failure = answered(409, "some_new_code");
  failure.detailCode = "type_cases_required";
  assert.equal(ui.refusalCode(failure), null);
  assert.equal(ui.refusal(failure).message, "Server words.");
});

test("a type that cannot be used is a refusal of the request, not an unknown outcome", () => {
  const failure = answered(422, "certified_type_unavailable");
  assert.equal(failure.outcome, "unknown", "the client reports it as unknown");
  const told = ui.requestFailure(failure);
  assert.equal(told.lost, false);
  assert.equal(told.message, "This workflow type is no longer offered here, so it cannot be used.");
});

test("a read the person's role may not make is told apart from a failure", () => {
  // A type's read rule refuses with 403; a draft it hides answers as if it did not exist.
  assert.equal(ui.readRefused(answered(403, "permission_denied", "x", false)), true);
  assert.equal(ui.readRefused(answered(403, "logic_scope", "x", false)), true);
  assert.equal(ui.readRefused(answered(404, "unavailable", "x", false)), true);
  // Anything else is a failure to read, to be tried again.
  assert.equal(ui.readRefused(answered(500, "service_unavailable", "x", false)), false);
  assert.equal(ui.readRefused(new Error("Studio is unavailable.")), false);
  assert.equal(ui.readRefused(undefined), false);
  assert.equal(
    ui.cannotOpen("This run's details"),
    "This run's details could not be opened with the current workspace and identity.",
  );
});
