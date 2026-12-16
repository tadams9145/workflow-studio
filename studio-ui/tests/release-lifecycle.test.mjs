import assert from "node:assert/strict";
import { test } from "node:test";
import {
  actionWarning,
  activationCasesLine,
  lifecycleActions,
  lifecycleNote,
  lifecycleRefusal,
  lifecycleWords,
  workflowsOf,
} from "../src/release-lifecycle.ts";

const owner = ["read", "approve_tool", "activate", "manage_releases"];

test("each state reads in people's words and an unknown one is unavailable", () => {
  assert.equal(
    lifecycleWords("published"),
    "Submitted, waiting for activation",
  );
  assert.equal(lifecycleWords("quarantined"), "Suspended");
  assert.equal(lifecycleWords("declined"), "Declined");
  assert.equal(lifecycleWords("retired"), "Retired");
  for (const status of [null, undefined, "", "withdrawn", "toString", 3])
    assert.equal(lifecycleWords(status), "Status unavailable", String(status));
});

test("a release owner is offered exactly the moves the state table allows", () => {
  assert.deepEqual(lifecycleActions("published", owner), [
    "activate",
    "decline",
    "quarantine",
  ]);
  assert.deepEqual(lifecycleActions("active", owner), ["quarantine", "retire"]);
  assert.deepEqual(lifecycleActions("quarantined", owner), [
    "restore",
    "retire",
  ]);
  assert.deepEqual(lifecycleActions("declined", owner), []);
  assert.deepEqual(lifecycleActions("retired", owner), []);
  assert.deepEqual(lifecycleActions("withdrawn", owner), []);
  assert.deepEqual(lifecycleActions(null, owner), []);
});

test("a control needs its right; reading grants none", () => {
  assert.deepEqual(lifecycleActions("published", ["read", "publish"]), []);
  assert.deepEqual(lifecycleActions("published", ["read", "activate"]), [
    "activate",
  ]);
  assert.deepEqual(lifecycleActions("active", ["read", "manage_releases"]), [
    "quarantine",
    "retire",
  ]);
});

test("final moves warn first", () => {
  assert.match(actionWarning("retire"), /final.*14 days/s);
  assert.match(actionWarning("decline"), /final.*never run/s);
  assert.equal(actionWarning("activate"), null);
});

test("each version's line says what its state means now", () => {
  const base = { release_id: "rel_a", version: 1, digest: "d" };
  assert.equal(
    lifecycleNote(
      { ...base, status: "declined", reason: "Needs an edge case" },
      null,
    ),
    "Declined: Needs an edge case",
  );
  assert.match(
    lifecycleNote(
      {
        ...base,
        status: "retired",
        decidable_until: "2026-12-25T00:00:00+00:00",
      },
      null,
    ),
    /until 2026-12-25/,
  );
  assert.equal(
    lifecycleNote({ ...base, status: "active" }, "rel_a"),
    "The current version.",
  );
  assert.match(
    lifecycleNote({ ...base, status: "active" }, "rel_b"),
    /newer version is current/,
  );
  assert.match(
    lifecycleNote({ ...base, status: "published", changed_by: "x" }, null),
    /Restored/,
  );
  assert.equal(lifecycleNote({ ...base, status: "unknown" }, null), null);
});

test("activation cases say whether they ran again", () => {
  assert.equal(activationCasesLine(null), null);
  assert.equal(
    activationCasesLine({ total: 4, passed: 4, ran_by: "o", ran_at: "t" }),
    "Cases run again at activation: 4 of 4 passed.",
  );
  assert.match(
    activationCasesLine({
      total: 4,
      passed: 4,
      ran_by: "o",
      ran_at: "t",
      rerun: false,
    }),
    /from submission stand/,
  );
});

test("the workflow list groups versions and names the current one", () => {
  const listed = workflowsOf([
    { id: "r1", workflow_id: "b-flow", version: 1, status: "retired" },
    { id: "r2", workflow_id: "b-flow", version: 2, status: "active" },
    { id: "r3", workflow_id: "b-flow", version: 3, status: "active" },
    { id: "r4", workflow_id: "a-flow", version: 1, status: "published" },
  ]);
  assert.deepEqual(listed, [
    { workflow_id: "a-flow", versions: 1, current: null },
    { workflow_id: "b-flow", versions: 3, current: 3 },
  ]);
});

test("refusals are worded, and anything else keeps the server's message", () => {
  assert.match(
    lifecycleRefusal({ code: "certification_required" }),
    /certification record/,
  );
  assert.match(
    lifecycleRefusal({ code: "type_cases_failing" }),
    /frozen cases/,
  );
  assert.equal(
    lifecycleRefusal({
      code: "release_retired",
      message: "Version 1 is retired.",
    }),
    "Version 1 is retired.",
  );
  assert.equal(
    lifecycleRefusal(null),
    "The version's state could not be changed.",
  );
});

test("a changed field shows both values, and an absent one says so", async () => {
  const { shownValue } = await import("../src/release-lifecycle.ts");
  assert.equal(shownValue("Revised"), "Revised");
  assert.equal(shownValue(null), "Not present");
  assert.equal(shownValue(undefined), "Not present");
  assert.equal(shownValue({ amount: 2 }), '{"amount":2}');
});

test("H8-02: Activate is offered only when the server says this person may activate", async () => {
  const { activationWithheld, releaseRowActions } =
    await import("../src/release-lifecycle.ts");
  // A confirmer, editor or submitter with the release owner's rights.
  assert.deepEqual(releaseRowActions("published", owner, false), [
    "decline",
    "quarantine",
  ]);
  // No answer, as from an older server, offers nothing: default deny.
  assert.deepEqual(releaseRowActions("published", owner, undefined), [
    "decline",
    "quarantine",
  ]);
  assert.deepEqual(releaseRowActions("published", owner, null), [
    "decline",
    "quarantine",
  ]);
  // An independent release owner is offered it.
  assert.deepEqual(releaseRowActions("published", owner, true), [
    "activate",
    "decline",
    "quarantine",
  ]);
  // The answer never adds a control the state or the rights do not allow.
  assert.deepEqual(releaseRowActions("active", owner, true), [
    "quarantine",
    "retire",
  ]);
  assert.deepEqual(releaseRowActions("published", ["read"], true), []);
  // The note names no one, and appears only where the control was withheld.
  assert.equal(
    activationWithheld("published", owner, false),
    "Another person must activate this version.",
  );
  assert.equal(activationWithheld("published", owner, true), null);
  assert.equal(activationWithheld("published", ["read"], false), null);
  assert.equal(activationWithheld("active", owner, false), null);
});

test("Releases says what it holds in words a screen reader announces", async () => {
  const { releasesOverview, versionsOverview, releasesUnavailable } =
    await import("../src/release-lifecycle.ts");
  assert.equal(releasesOverview(null, 0, false), "Loading versions…");
  assert.equal(releasesOverview(null, 0, true), "");
  assert.equal(
    releasesOverview([], 0, false),
    "No version has been submitted yet.",
  );
  assert.equal(
    releasesOverview([{}, {}], 1, false),
    "1 workflow has submitted versions. Choose one to see its versions.",
  );
  assert.equal(
    releasesOverview([{}, {}, {}], 2, false),
    "2 workflows have submitted versions. Choose one to see its versions.",
  );
  assert.equal(versionsOverview(null, null, false), "");
  assert.equal(versionsOverview("flow", null, false), "Loading flow…");
  const base = { digest: "d", status: "active" };
  assert.equal(
    versionsOverview(
      "flow",
      {
        workflow_id: "flow",
        current: "r2",
        versions: [
          { ...base, release_id: "r2", version: 2 },
          { ...base, release_id: "r1", version: 1 },
        ],
      },
      false,
    ),
    "flow has 2 versions. Version 2 is current.",
  );
  assert.equal(
    versionsOverview(
      "flow",
      {
        workflow_id: "flow",
        current: null,
        versions: [{ ...base, release_id: "r1", version: 1 }],
      },
      false,
    ),
    "flow has 1 version. No version is active.",
  );
  assert.match(releasesUnavailable, /^Your role cannot manage releases\./);
});

test("only a release right opens Releases; a requester's direct link is refused in words", async () => {
  const { reachableViews } = await import("../src/views/view-contract.ts");
  const opens = (rights) =>
    reachableViews(rights).some((view) => view.id === "releases");
  assert.equal(opens(["read", "submit"]), false); // requester
  assert.equal(opens(["read", "review"]), false); // reviewer
  assert.equal(opens(["read", "activate", "manage_releases"]), true); // release owner
  assert.equal(opens(["read", "author", "publish"]), true); // analyst
});

test("a person without the activate right is told who activates a submitted version", async () => {
  const { activationRoleNote } = await import("../src/release-lifecycle.ts");
  const said =
    "Your role cannot activate versions. A release owner activates this version after reading its evidence.";
  assert.equal(
    activationRoleNote("published", ["read", "author", "publish"]),
    said,
  ); // analyst
  assert.equal(activationRoleNote("published", ["read", "submit"]), said);
  // Not for a person who holds the right, nor for any other state.
  assert.equal(
    activationRoleNote("published", ["read", "activate", "manage_releases"]),
    null,
  );
  for (const status of ["active", "quarantined", "declined", "retired", null])
    assert.equal(
      activationRoleNote(status, ["read", "publish"]),
      null,
      String(status),
    );
});

test("a pricing v2 review closed by its version's retirement reads that way", async () => {
  const { runStatusWords } = await import("../src/pricing-v2.ts");
  assert.equal(runStatusWords("closed"), "closed because its version was retired");
  assert.equal(runStatusWords("expired"), "expired before a decision");
});
