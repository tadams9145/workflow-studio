import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  entryPoints: [new URL("../src/release-steps.ts", import.meta.url).pathname],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const {
  caseProgress,
  confirmationKey,
  recordedFrom,
  recordedVersion,
  releaseSteps,
} = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const confirmation = (over = {}) => ({
  revision: 4,
  results_digest: "sha256:run",
  summary_digest: "sha256:summary",
  confirmed_by: "analyst",
  confirmed_at: "2026-12-03T12:00:00Z",
  ...over,
});
const recorded = (over = {}) => ({
  workflow: "finance-acr-demo-v1",
  version: 3,
  revision: 4,
  confirmation: confirmationKey(confirmation()),
  ...over,
});

test("a version counts as this draft's only for the same workflow, revision and confirmation", () => {
  const mine = (record, over = {}) =>
    recordedVersion(record, {
      workflow: "finance-acr-demo-v1",
      revision: 4,
      confirmation: confirmationKey(confirmation()),
      ...over,
    });
  assert.equal(mine(recorded()), 3);
  // An older submitted revision is not the draft that was saved since.
  assert.equal(mine(recorded(), { revision: 5 }), null);
  // The same draft confirmed again for other results has not been submitted.
  assert.equal(
    mine(recorded(), {
      confirmation: confirmationKey(
        confirmation({ confirmed_at: "2026-12-03T13:00:00Z" }),
      ),
    }),
    null,
  );
  assert.equal(mine(recorded(), { confirmation: null }), null);
  // A record read for another workflow that arrives late says nothing about this one.
  assert.equal(mine(recorded({ workflow: "supplier-review" })), null);
  for (const unknown of ["none", "checking", "unknown"])
    assert.equal(mine(unknown), null);
});

test("an evidence answer is used only when it is the version that was asked for", () => {
  const asked = { id: "rel_1", workflow_id: "finance-acr-demo-v1", version: 3 };
  const answer = (over = {}) => ({
    release_id: "rel_1",
    workflow_id: "finance-acr-demo-v1",
    version: 3,
    revision: 4,
    confirmation: confirmation(),
    ...over,
  });
  assert.deepEqual(recordedFrom(answer(), asked), recorded());
  assert.equal(recordedFrom(answer({ release_id: "rel_2" }), asked), "unknown");
  assert.equal(
    recordedFrom(answer({ workflow_id: "supplier-review" }), asked),
    "unknown",
  );
  assert.equal(recordedFrom(answer({ version: 2 }), asked), "unknown");
  assert.equal(recordedFrom(answer({ confirmation: null }), asked), "unknown");
  assert.equal(recordedFrom(null, asked), "unknown");
});

test("Submit never offers a submission it cannot tell from one already made", () => {
  const confirmed = { results_digest: "sha256:run" };
  const ready = cases({ confirmation: confirmed, blockers: [], ready: true });
  const at = (versions, submitted = null) =>
    told(
      steps({ progress: caseProgress(ready, false, submitted, versions) }),
    )[2];
  assert.deepEqual(at("known"), [
    "Submit",
    "now",
    "Ready to submit for activation",
  ]);
  assert.deepEqual(at("checking"), [
    "Submit",
    "now",
    "Confirmed. Checking for a submitted version",
  ]);
  assert.deepEqual(at("unknown"), [
    "Submit",
    "now",
    "Confirmed. Submitted versions could not be checked",
  ]);
  // A version found for this draft reads the same as one submitted a moment ago.
  assert.deepEqual(at("known", 3), [
    "Submit",
    "done",
    "Version 3 submitted for activation",
  ]);
});

const run = (passes, digest = "sha256:run") => ({
  results: passes.map((passed) => ({ passed })),
  results_digest: digest,
});
const cases = (over = {}) => ({
  run: run([true, true, true]),
  confirmation: null,
  can_confirm: true,
  ready: false,
  blockers: ["Confirm the summary."],
  ...over,
});
const steps = (over = {}) =>
  releaseSteps({
    saved: true,
    unsaved: false,
    progress: caseProgress(cases(), false, null),
    canPublish: true,
    ...over,
  });
const told = (list) =>
  list.map((step) => [step.title, step.state, step.status]);

test("a draft that is not saved is at Build, and the later steps wait", () => {
  assert.deepEqual(
    told(steps({ saved: false, unsaved: true, progress: null })),
    [
      ["Build", "now", "Not saved yet"],
      ["Test", "later", "Save the draft to test it"],
      ["Submit", "later", "Pass the example cases first"],
    ],
  );
  assert.deepEqual(told(steps({ unsaved: true }))[0], [
    "Build",
    "now",
    "Unsaved changes",
  ]);
  // An edit sends a draft that had reached Submit back to Build.
  assert.deepEqual(
    told(steps({ unsaved: true })).map(([, state]) => state),
    ["now", "later", "later"],
  );
});

test("a saved draft is at Test until the server allows its summary to be confirmed", () => {
  const at = (state, dirty = false) =>
    told(steps({ progress: state && caseProgress(state, dirty, null) }));
  assert.deepEqual(at(null), [
    ["Build", "done", "Draft saved"],
    ["Test", "now", "Reading the example cases"],
    ["Submit", "later", "Pass the example cases first"],
  ]);
  // Cases that cannot be read are said to be unread, not still on their way.
  assert.deepEqual(told(steps({ progress: "unread" })).slice(1), [
    ["Test", "now", "Example cases could not be read"],
    ["Submit", "later", "Pass the example cases first"],
  ]);
  assert.deepEqual(at(cases({ run: null, can_confirm: false }))[1], [
    "Test",
    "now",
    "Example cases not run yet",
  ]);
  assert.deepEqual(
    at(cases({ run: run([true, false, true]), can_confirm: false }))[1],
    ["Test", "now", "2 of 3 cases passed"],
  );
  // Every case passing is not enough when the server still asks for more cases.
  assert.deepEqual(
    at(cases({ run: run([true, true]), can_confirm: false }))[1],
    ["Test", "now", "2 cases passed, but more are needed"],
  );
  // Cases edited here and not run again are not results.
  assert.deepEqual(at(cases(), true)[1], [
    "Test",
    "now",
    "Cases changed. Run them again",
  ]);
  assert.deepEqual(at(cases())[1], ["Test", "done", "All 3 cases passed"]);
});

test("Submit follows the summary, the server's readiness and who may publish", () => {
  const confirmed = { results_digest: "sha256:run" };
  const at = (state, over = {}, submitted = null) =>
    told(
      steps({ progress: caseProgress(state, false, submitted), ...over }),
    )[2];
  assert.deepEqual(at(cases()), [
    "Submit",
    "now",
    "Read and confirm the summary",
  ]);
  // A confirmation of earlier results does not count for these.
  assert.deepEqual(
    at(cases({ confirmation: { results_digest: "sha256:earlier" } })),
    ["Submit", "now", "Read and confirm the summary"],
  );
  assert.deepEqual(
    at(cases({ confirmation: confirmed, blockers: ["One.", "Two."] })),
    ["Submit", "now", "2 things to do before submitting"],
  );
  assert.deepEqual(at(cases({ confirmation: confirmed, blockers: ["One."] })), [
    "Submit",
    "now",
    "1 thing to do before submitting",
  ]);
  assert.deepEqual(at(cases({ confirmation: confirmed, blockers: [] })), [
    "Submit",
    "now",
    "Not ready to submit yet",
  ]);
  const ready = cases({ confirmation: confirmed, blockers: [], ready: true });
  assert.deepEqual(at(ready), [
    "Submit",
    "now",
    "Ready to submit for activation",
  ]);
  assert.deepEqual(at(ready, { canPublish: false }), [
    "Submit",
    "now",
    "Ready for a person who may publish",
  ]);
  assert.deepEqual(at(ready, {}, 4), [
    "Submit",
    "done",
    "Version 4 submitted for activation",
  ]);
});

test("at most one step is the one to do now, and none before it is unfinished", () => {
  const confirmed = { results_digest: "sha256:run" };
  const every = [
    steps({ saved: false, unsaved: true, progress: null }),
    steps({ unsaved: true }),
    steps({ progress: null }),
    steps({ progress: caseProgress(cases({ run: null }), false, null) }),
    steps(),
    steps({
      progress: caseProgress(
        cases({ confirmation: confirmed, blockers: [], ready: true }),
        false,
        7,
      ),
    }),
  ];
  for (const list of every) {
    const states = list.map((step) => step.state).join(" ");
    assert.match(states, /^(done )*(now( later)*|done)$/, states);
    assert.deepEqual(
      list.map((step) => step.key),
      ["build", "test", "submit"],
    );
  }
});
