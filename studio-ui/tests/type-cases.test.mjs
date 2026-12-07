// Editing a certified type's example cases, and reading the server's case state for the screen.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `export * from "./src/type-cases.ts";`,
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

const form = [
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
];
const observed = [{ name: "queue", label: "Queue", path: ["queue"], choices: [] }];
const formCase = {
  name: "new-ticket",
  form: { age_minutes: "0" },
  inputs: null,
  action: "approve",
  expected_outcome: "approved",
  expected: { queue: "standard" },
};
const requestCase = {
  name: "stored-request",
  form: null,
  inputs: { age_minutes: 5, severity: "normal" },
  action: "reject",
  expected_outcome: "returned",
  expected: {},
};

test("a case with form values is edited through the form; a complete request is read-only", () => {
  assert.equal(ui.caseMode(formCase), "form");
  assert.equal(ui.caseMode(requestCase), "request");
  assert.deepEqual(ui.editableParts(formCase), [
    "name",
    "form",
    "action",
    "expected_outcome",
    "expected",
  ]);
  assert.deepEqual(ui.editableParts(requestCase), [
    "name",
    "action",
    "expected_outcome",
    "expected",
  ]);
});

test("a form value left out of a case shows the form's default", () => {
  assert.equal(ui.formValue(formCase, form[0]), "0");
  assert.equal(ui.formValue(formCase, form[1]), "normal");
  const edited = ui.setFormValue(formCase, form[1], "critical");
  assert.deepEqual(edited.form, { age_minutes: "0", severity: "critical" });
  assert.deepEqual(formCase.form, { age_minutes: "0" }, "the original is unchanged");
  // A complete request has no form to change.
  assert.equal(ui.setFormValue(requestCase, form[0], "3"), requestCase);
});

test("an expected value can be stated, changed or left unstated", () => {
  assert.deepEqual(ui.setExpected(formCase, "queue", "urgent").expected, { queue: "urgent" });
  assert.deepEqual(ui.setExpected(formCase, "queue", "").expected, {});
  assert.deepEqual(ui.setExpected(requestCase, "queue", "standard").expected, {
    queue: "standard",
  });
});

test("a new case uses the form's defaults and a name no other case has", () => {
  const added = ui.newCase(form, [formCase, { ...formCase, name: "case-2" }]);
  assert.deepEqual(added, {
    name: "case-3",
    form: { age_minutes: "10", severity: "normal" },
    inputs: null,
    action: "approve",
    expected_outcome: "approved",
    expected: {},
  });
  assert.equal(ui.newCase(form, [{ ...formCase, name: "case-3" }, formCase, formCase]).name, "case-4");
});

test("the cases sent keep only the request each case has", () => {
  assert.deepEqual(ui.casesBody(4, [formCase, requestCase]), {
    revision: 4,
    cases: [
      {
        name: "new-ticket",
        form: { age_minutes: "0" },
        action: "approve",
        expected_outcome: "approved",
        expected: { queue: "standard" },
      },
      {
        name: "stored-request",
        inputs: { age_minutes: 5, severity: "normal" },
        action: "reject",
        expected_outcome: "returned",
        expected: {},
      },
    ],
  });
});

test("problems the screen can name before sending: the number of cases and their names", () => {
  assert.deepEqual(ui.caseProblems([formCase, formCase]), [
    "Write between 3 and 12 cases.",
    "new-ticket: give every case its own name.",
  ]);
  assert.deepEqual(
    ui.caseProblems([formCase, { ...formCase, name: "Bad name" }, { ...formCase, name: "c" }]),
    ["Bad name: use lower-case letters, digits, dots or dashes for the name."],
  );
  assert.deepEqual(ui.caseProblems([formCase, { ...formCase, name: "b" }, { ...formCase, name: "c" }]), []);
});

const run = {
  mode: "synthetic/offline",
  revision: 2,
  results_digest: "r".repeat(64),
  ran_by: "analyst",
  ran_at: "2026-12-04T17:50:00Z",
  results: [
    {
      name: "aging-ticket",
      passed: false,
      action: "approve",
      expected_outcome: "approved",
      actual_outcome: "approved",
      status: "completed",
      failures: ["Expected queue to be standard, but it was urgent."],
      expected: { queue: "standard" },
      observed: { queue: "urgent" },
    },
    {
      name: "held",
      passed: false,
      action: "reject",
      expected_outcome: "returned",
      actual_outcome: null,
      status: "blocked",
      failures: ["The run ended as blocked before a decision was recorded."],
      expected: {},
      observed: { queue: null },
    },
  ],
};

test("each result is read as the server judged it, with expectations beside observations", () => {
  assert.deepEqual(ui.resultRows(run, observed), [
    {
      name: "aging-ticket",
      passed: false,
      action: "Approve",
      outcome: "Approved",
      expectedOutcome: "Approved",
      values: [{ label: "Queue", expected: "standard", observed: "urgent" }],
      failures: ["Expected queue to be standard, but it was urgent."],
    },
    {
      name: "held",
      passed: false,
      action: "Return",
      outcome: "Not decided (blocked)",
      expectedOutcome: "Returned",
      values: [{ label: "Queue", expected: "Not stated", observed: "None" }],
      failures: ["The run ended as blocked before a decision was recorded."],
    },
  ]);
});

const state = (more = {}) => ({
  workflow_id: "ticket-desk",
  revision: 2,
  cases: [formCase],
  edited_by: null,
  edited_at: null,
  run,
  confirmation: null,
  summary: { digest: "s".repeat(64) },
  can_confirm: true,
  ready: false,
  blockers: ["Read and confirm the summary for these results."],
  ...more,
});

test("the screen follows the server's state and never runs ahead of unsaved case edits", () => {
  assert.deepEqual(ui.caseStateView(state(), false), {
    blockers: ["Read and confirm the summary for these results."],
    canConfirm: true,
    canSubmit: false,
  });
  // Submit is offered only when the server says the draft is ready, as on the pricing review.
  assert.equal(ui.caseStateView(state({ ready: true, blockers: [] }), false).canSubmit, true);
  assert.equal(ui.caseStateView(state({ ready: true, blockers: [] }), true).canSubmit, false);
  // Edited cases must be run again before anything else.
  assert.deepEqual(ui.caseStateView(state(), true), {
    blockers: ["Run the changed cases."],
    canConfirm: false,
    canSubmit: false,
  });
  // The server's threshold decides whether a summary may be confirmed.
  assert.equal(ui.caseStateView(state({ can_confirm: false }), false).canConfirm, false);
  // A summary confirmed for these results is not offered again.
  const confirmed = {
    revision: 2,
    results_digest: run.results_digest,
    summary_digest: "s".repeat(64),
    confirmed_by: "analyst",
    confirmed_at: "2026-12-04T17:51:00Z",
  };
  assert.equal(ui.caseStateView(state({ confirmation: confirmed }), false).canConfirm, false);
  assert.equal(ui.caseStateView(state({ run: null }), false).canConfirm, false);
  assert.deepEqual(ui.caseStateView(null, false), { blockers: [], canConfirm: false, canSubmit: false });
});

test("each case route is sent where the server expects it", async () => {
  const sent = [];
  const api = async (path, method = "GET", body) => {
    sent.push([path, method, body]);
    return state();
  };
  await ui.readCases(api, "ticket desk", 2);
  await ui.runCases(api, "ticket desk", 2, [formCase]);
  await ui.confirmCases(api, "ticket desk", state());
  assert.deepEqual(sent, [
    ["/workflows/ticket%20desk/cases?revision=2", "GET", undefined],
    ["/workflows/ticket%20desk/cases/test", "POST", ui.casesBody(2, [formCase])],
    [
      "/workflows/ticket%20desk/cases/confirm",
      "POST",
      { revision: 2, results_digest: run.results_digest, summary_digest: "s".repeat(64) },
    ],
  ]);
});

test("a submission's answer is shown only where it was started", () => {
  const started = ui.submissionContext("lab:analyst", "ticket-desk");
  assert.equal(ui.submissionBelongs(started, ui.submissionContext("lab:analyst", "ticket-desk")), true);
  assert.equal(ui.submissionBelongs(started, ui.submissionContext("lab:analyst", "ticket-broken")), false);
  assert.equal(ui.submissionBelongs(started, ui.submissionContext("lab:reviewer", "ticket-desk")), false);
  assert.equal(ui.submissionBelongs(started, ui.submissionContext("lab:analyst", undefined)), false);
});

test("a refusal that means the server's cases changed reloads them for a fresh confirmation", () => {
  for (const code of ["type_results_changed", "type_summary_changed", "type_cases_required"])
    assert.equal(ui.reloadsCases(code), true, code);
  for (const code of ["type_cases_failing", "type_invalid_cases", "draft_conflict", null])
    assert.equal(ui.reloadsCases(code), false, String(code));
});

test("values are trimmed when the cases are sent, not while they are typed", () => {
  const typed = {
    ...formCase,
    form: { age_minutes: " 12 " },
    expected: { queue: " very urgent " },
  };
  assert.deepEqual(ui.setExpected(formCase, "queue", "very ").expected, { queue: "very " });
  const [sent] = ui.casesBody(2, [typed]).cases;
  assert.deepEqual(sent.form, { age_minutes: "12" });
  assert.deepEqual(sent.expected, { queue: "very urgent" });
});

test("the arrival of results and of a confirmation is announced", () => {
  assert.equal(ui.runAnnouncement(run), "Cases ran: 0 of 2 passed.");
  assert.equal(
    ui.runAnnouncement({ ...run, results: run.results.map((r) => ({ ...r, passed: true })) }),
    "Cases ran: 2 of 2 passed.",
  );
  assert.equal(ui.CONFIRMED_ANNOUNCEMENT, "Summary confirmed.");
});

test("every case states a value for every observed field", () => {
  const missing = { ...formCase, name: "new-case", expected: {} };
  const blank = { ...formCase, name: "blank", expected: { queue: "  " } };
  assert.deepEqual(ui.missingExpectations([formCase, missing, blank], observed), [
    { index: 1, name: "queue" },
    { index: 2, name: "queue" },
  ]);
  assert.deepEqual(ui.missingExpectations([formCase], observed), []);
});

test("the server's refusal of a missing expectation is placed beside each empty field", () => {
  const missing = { ...formCase, name: "new-case", expected: {} };
  const words = "Case “new-case” needs an expected value for Queue.";
  const placed = ui.expectationRefusals("type_invalid_cases", words, [formCase, missing], observed);
  assert.deepEqual([...placed], [["1:queue", words]]);
  // Another refusal, or one with no empty expectation to point at, is placed nowhere.
  assert.equal(ui.expectationRefusals("type_cases_failing", words, [formCase, missing], observed).size, 0);
  assert.equal(ui.expectationRefusals("type_invalid_cases", words, [formCase], observed).size, 0);
});

const twoObserved = [
  { name: "queue", label: "Queue", path: ["queue"], choices: [] },
  { name: "tier", label: "Tier", path: ["tier"], choices: [] },
];

test("the server's refusal names a case and its fields, and is placed beside exactly those", () => {
  const first = { ...formCase, name: "first", expected: {} };
  const second = { ...formCase, name: "second", expected: {} };
  const words = "Case “second” needs expected values for queue, tier.";
  assert.deepEqual(ui.parseMissingExpectations(words), { name: "second", fields: ["queue", "tier"] });
  assert.deepEqual(ui.parseMissingExpectations("Case “a” needs expected values for queue."), {
    name: "a",
    fields: ["queue"],
  });
  assert.equal(ui.parseMissingExpectations("Something else."), null);
  const placed = ui.expectationRefusals("type_invalid_cases", words, [first, second], twoObserved);
  // Only the case the server named, though the first case lacks values too.
  assert.deepEqual([...placed.keys()], ["1:queue", "1:tier"]);
  // One field named of two.
  const one = ui.expectationRefusals(
    "type_invalid_cases",
    "Case “first” needs expected values for tier.",
    [first, second],
    twoObserved,
  );
  assert.deepEqual([...one.keys()], ["0:tier"]);
});

test("an expectation left blank is not sent, so the server can name it", () => {
  const blank = { ...formCase, expected: { queue: "   " } };
  assert.deepEqual(ui.casesBody(2, [blank]).cases[0].expected, {});
});

test("an answer is applied only if nothing on the panel changed since its request began", () => {
  const panel = new ui.PanelChanges();
  const first = panel.begin();
  assert.equal(first(), true);
  // A change of any kind: an edit, an add, a discard, or another action or read beginning.
  panel.change();
  assert.equal(first(), false);
  const read = panel.begin();
  const run = panel.begin();
  assert.equal(read(), false, "a newer action invalidates an older read");
  assert.equal(run(), true);
});
