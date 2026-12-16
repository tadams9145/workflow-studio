import assert from "node:assert/strict";
import { test } from "node:test";
import * as versionStatus from "../src/version-status.ts";

const {
  headingVersion,
  orderVersions,
  panelHeading,
  releaseStanding,
  shownVersion,
  suspensionControl,
  versionBadge,
  versionStatusWords,
} = versionStatus;

const submittedWords = "Submitted, waiting for activation";

test("a version's status reads in the words people use", () => {
  assert.equal(versionStatusWords("published"), submittedWords);
  assert.equal(versionStatusWords("active"), "Active");
  assert.equal(versionStatusWords("quarantined"), "Suspended");
  for (const status of [undefined, null, "", "archived", 3, "toString"])
    assert.equal(versionStatusWords(status), null, String(status));
});

test("the heading keeps its earlier label while a status has not been read", () => {
  for (const status of [undefined, null]) {
    assert.equal(versionBadge(2, status), "Published · v2");
    assert.deepEqual(headingVersion(false, { version: 5 }, status), {
      label: "Published · v5",
      state: "published",
    });
  }
  assert.equal(versionBadge(2), "Published · v2");
});

test("a status this screen does not know is called unavailable, never submitted", () => {
  for (const status of ["", "archived", 3, "toString"]) {
    assert.equal(versionBadge(2, status), "Status unavailable · v2");
    assert.deepEqual(headingVersion(false, { version: 5 }, status), {
      label: "Status unavailable · v5",
      state: "unavailable",
    });
    assert.deepEqual(
      releaseStanding({
        status,
        changed_by: "release-owner",
        changed_at: "2026-12-03T15:30:00Z",
      }),
      {
        status: "Status unavailable",
        changeLabel: "Last changed by",
        change: "release-owner at 2026-12-03T15:30:00Z",
        note: "This version's status could not be read, so it cannot be changed here.",
      },
    );
    assert.equal(releaseStanding({ status }).change, "Not recorded");
    assert.equal(suspensionControl(true, status), null);
  }
});

test("only a person who may manage releases is offered suspend or restore", () => {
  assert.equal(suspensionControl(true, "published"), "suspend");
  assert.equal(suspensionControl(true, "active"), "suspend");
  assert.equal(suspensionControl(true, "quarantined"), "restore");
  for (const status of ["published", "active", "quarantined"])
    assert.equal(suspensionControl(false, status), null, status);
  assert.equal(suspensionControl(true, undefined), null);
  assert.equal(suspensionControl(true, "retired"), null);
});

test("the release panel keeps its wording for a version that was submitted and never changed", () => {
  assert.deepEqual(
    releaseStanding({
      status: "published",
      changed_by: null,
      changed_at: null,
    }),
    {
      status: submittedWords,
      changeLabel: "Activated by",
      change: "Not yet",
      note: null,
    },
  );
  assert.deepEqual(releaseStanding({ status: "published" }).change, "Not yet");
  assert.deepEqual(
    releaseStanding({
      status: "active",
      changed_by: "release-owner",
      changed_at: "2026-12-03T14:09:00Z",
    }),
    {
      status: "Active",
      changeLabel: "Activated by",
      change: "release-owner at 2026-12-03T14:09:00Z",
      note: null,
    },
  );
});

test("the release panel says who suspended a version and what that means", () => {
  const suspended = releaseStanding({
    status: "quarantined",
    changed_by: "release-owner",
    changed_at: "2026-12-03T15:00:00Z",
  });
  assert.equal(suspended.status, "Suspended");
  assert.equal(suspended.changeLabel, "Suspended by");
  assert.equal(suspended.change, "release-owner at 2026-12-03T15:00:00Z");
  assert.match(suspended.note, /New requests are refused/);
  assert.match(suspended.note, /restored and activated again/);
});

test("a restored version keeps the submitted status label and says it was restored on its own lines", () => {
  const restored = releaseStanding({
    status: "published",
    changed_by: "release-owner",
    changed_at: "2026-12-03T15:30:00Z",
  });
  assert.equal(restored.status, submittedWords);
  assert.equal(restored.changeLabel, "Restored by");
  assert.equal(restored.change, "release-owner at 2026-12-03T15:30:00Z");
  assert.equal(
    restored.note,
    "This version was restored. It must be activated again before requests can run.",
  );
});

test("the builder heading and the release panel use the same words for a status", () => {
  const release = { version: 2 };
  assert.deepEqual(headingVersion(true, release, "active"), {
    label: "Unsaved draft",
    state: "unsaved",
  });
  assert.deepEqual(headingVersion(false, null, "active"), {
    label: "Draft",
    state: "draft",
  });
  assert.deepEqual(headingVersion(false, release, "published"), {
    label: `${submittedWords} · v2`,
    state: "submitted",
  });
  assert.deepEqual(headingVersion(false, release, "active"), {
    label: "Active · v2",
    state: "active",
  });
  assert.deepEqual(headingVersion(false, release, "quarantined"), {
    label: "Suspended · v2",
    state: "suspended",
  });
  for (const status of ["published", "active", "quarantined"])
    for (const changed_by of [null, "release-owner"])
      assert.equal(
        headingVersion(false, release, status).label,
        `${releaseStanding({ status, changed_by, changed_at: "t" }).status} · v2`,
        `${status} ${changed_by}`,
      );
});

const version = (id, number, over = {}) => ({
  id,
  workflow_id: "pricing",
  version: number,
  digest: "0".repeat(64),
  created_at: "2026-12-03T12:00:00Z",
  ...over,
});

test("every version of the workflow is offered, newest first", () => {
  const listed = [
    version("one", 1, { status: "active" }),
    version("other", 9, { workflow_id: "other" }),
    version("three", 3),
    version("two", 2, { status: "quarantined" }),
  ];
  assert.deepEqual(
    orderVersions(listed, "pricing", null).map((item) => item.id),
    ["three", "two", "one"],
  );
  assert.equal(orderVersions(listed, "pricing", null)[2].status, "active");
  assert.deepEqual(orderVersions(listed, "missing", null), []);
  assert.deepEqual(orderVersions([], "pricing", null), []);
});

test("a version just submitted is offered even when the list does not have it", () => {
  const submitted = version("new", 2);
  assert.deepEqual(
    orderVersions([version("one", 1)], "pricing", submitted).map(
      (item) => item.id,
    ),
    ["new", "one"],
  );
  assert.deepEqual(orderVersions([], "pricing", submitted), [submitted]);
  // The listed copy is used when there is one, because it carries the status.
  const listed = version("new", 2, { status: "published" });
  assert.deepEqual(orderVersions([listed], "pricing", submitted), [listed]);
  assert.deepEqual(
    orderVersions([], "pricing", version("x", 1, { workflow_id: "other" })),
    [],
  );
});

test("the newest version is shown unless another is chosen", () => {
  const versions = [version("three", 3), version("two", 2), version("one", 1)];
  assert.equal(shownVersion(versions, undefined, null).id, "three");
  assert.equal(shownVersion(versions, "one", null).id, "one");
  assert.equal(shownVersion(versions, "gone", null).id, "three");
  assert.equal(shownVersion([], "one", null), null);
  // A version submitted in this session is the one shown until another is chosen.
  assert.equal(shownVersion(versions, undefined, version("two", 2)).id, "two");
  assert.equal(shownVersion(versions, "one", version("two", 2)).id, "one");
  assert.equal(shownVersion(versions, undefined, version("x", 7)).id, "three");
});

test("the heading for a release panel never uses a status read on an earlier visit", () => {
  const listed = version("two", 2, { status: "quarantined" });
  const label = (selected, read) => {
    const { release, status } = panelHeading(selected, read);
    return headingVersion(false, release, status, true).label;
  };
  // What the panel has read since it was put on screen is shown.
  assert.equal(label(listed, { id: "two", status: "active" }), "Active · v2");
  // When the panel is put on screen again nothing has been read yet: the list's status is shown.
  assert.equal(
    label(listed, { id: "two", status: undefined }),
    "Suspended · v2",
  );
  assert.equal(label(listed, undefined), "Suspended · v2");
  // What was read for another version says nothing about this one.
  assert.equal(
    label(listed, { id: "one", status: "active" }),
    "Suspended · v2",
  );
  // With no status from the list either, it is unavailable rather than the earlier wording.
  for (const read of [undefined, { id: "two", status: undefined }])
    assert.deepEqual(
      headingVersion(
        false,
        ...Object.values(panelHeading(version("two", 2), read)),
        true,
      ),
      { label: "Status unavailable · v2", state: "unavailable" },
    );
  assert.deepEqual(panelHeading(listed, undefined).release, listed);
  // The general builder's heading keeps its earlier wording while nothing has been read.
  assert.equal(headingVersion(false, { version: 2 }).label, "Published · v2");
});

test("a person shown no draft reads the state of the version requests go to, never Draft", () => {
  const { versionsHeading } = versionStatus;
  const listed = [
    { id: "a", workflow_id: "w", version: 1, status: "active" },
    { id: "b", workflow_id: "w", version: 2, status: "published" },
    { id: "c", workflow_id: "other", version: 9, status: "active" },
  ];
  assert.deepEqual(versionsHeading(listed, "w"), { label: "Active · v1", state: "active" });
  assert.deepEqual(versionsHeading(listed.slice(1), "w"), {
    label: "Submitted, waiting for activation · v2",
    state: "submitted",
  });
  assert.deepEqual(
    versionsHeading([{ id: "d", workflow_id: "w", version: 3, status: "quarantined" }], "w"),
    { label: "Suspended · v3", state: "suspended" },
  );
  assert.deepEqual(versionsHeading([{ id: "e", workflow_id: "w", version: 4 }], "w"), {
    label: "Status unavailable · v4",
    state: "unavailable",
  });
  assert.deepEqual(versionsHeading([], "w"), { label: "No version yet", state: "none" });
  assert.deepEqual(versionsHeading(null, "w"), {
    label: "Version status unavailable",
    state: "unavailable",
  });
  for (const listing of [listed, [], null])
    assert.doesNotMatch(versionsHeading(listing, "w").label, /Draft/);
});

test("a declined or retired version reads as such and offers no change (lane 9D)", () => {
  assert.equal(versionStatusWords("declined"), "Declined");
  assert.equal(versionStatusWords("retired"), "Retired");
  assert.deepEqual(headingVersion(false, { version: 3 }, "retired"), {
    label: "Retired · v3",
    state: "retired",
  });
  assert.deepEqual(headingVersion(false, { version: 4 }, "declined"), {
    label: "Declined · v4",
    state: "declined",
  });
  assert.equal(suspensionControl(true, "retired"), null);
  assert.equal(suspensionControl(true, "declined"), null);
  const retired = releaseStanding({ status: "retired", changed_by: "release-owner", changed_at: "t" });
  assert.equal(retired.status, "Retired");
  assert.equal(retired.changeLabel, "Retired by");
  const declined = releaseStanding({ status: "declined", changed_by: "release-owner", changed_at: "t" });
  assert.equal(declined.status, "Declined");
  assert.equal(declined.changeLabel, "Declined by");
  // A requester shown no draft reads the newest version's real state.
  assert.deepEqual(
    versionStatus.versionsHeading([{ id: "a", workflow_id: "w", version: 2, status: "retired" }], "w"),
    { label: "Retired · v2", state: "retired" },
  );
});
