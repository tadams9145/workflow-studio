import assert from "node:assert/strict";
import { test } from "node:test";
import * as rights from "../src/authoring-rights.ts";

const { authoringRights, importIfAllowed, importRefusal, isCertifiedType } =
  rights;

const analyst = ["read", "author", "publish"];
const developer = ["read", "submit", "author", "author_uncertified", "publish"];
const certified = { certified: true };
const other = { certified: false };
const pricingReview = "finance-acr-demo-v1";

test("an analyst builds the certified type and reads every other workflow", () => {
  assert.deepEqual(authoringRights(analyst, certified), {
    canAuthor: true,
    certifiedOnly: false,
    canPublish: true,
    canStart: true,
    offersBlank: false,
    offersCertified: true,
    canImport: true,
  });
  assert.deepEqual(authoringRights(analyst, other), {
    canAuthor: false,
    certifiedOnly: true,
    canPublish: false,
    canStart: true,
    offersBlank: false,
    offersCertified: true,
    canImport: true,
  });
});

test("a developer builds any workflow and may start a blank one", () => {
  for (const workflow of [certified, other, null])
    assert.deepEqual(authoringRights(developer, workflow), {
      canAuthor: true,
      certifiedOnly: false,
      canPublish: true,
      canStart: true,
      offersBlank: true,
      offersCertified: true,
      canImport: true,
    });
});

test("a session from a server without the new permission is treated as an analyst's", () => {
  const legacy = ["read", "author", "review", "submit"];
  assert.equal(authoringRights(legacy, certified).canAuthor, true);
  assert.equal(authoringRights(legacy, other).canAuthor, false);
  assert.equal(authoringRights(legacy, other).certifiedOnly, true);
  assert.equal(authoringRights(legacy, other).offersBlank, false);
});

test("with no workflow open an author is not told the builder is read-only", () => {
  assert.equal(authoringRights(analyst, null).canAuthor, true);
  assert.equal(authoringRights(analyst, null).certifiedOnly, false);
});

test("a person with neither right cannot author, start, import or publish", () => {
  for (const permissions of [
    [],
    ["read"],
    ["read", "review"],
    ["read", "submit"],
  ])
    for (const workflow of [certified, other, null])
      assert.deepEqual(authoringRights(permissions, workflow), {
        canAuthor: false,
        certifiedOnly: false,
        canPublish: false,
        canStart: false,
        offersBlank: false,
        offersCertified: false,
        canImport: false,
      });
});

test("publishing a workflow that is not a certified type needs the wider right as well", () => {
  const publish = (permissions, workflow) =>
    authoringRights(permissions, workflow).canPublish;
  // Publish alone covers certified types only, with or without the right to author.
  for (const permissions of [["read", "publish"], analyst]) {
    assert.equal(publish(permissions, certified), true, String(permissions));
    assert.equal(publish(permissions, other), false, String(permissions));
  }
  for (const permissions of [
    ["read", "publish", "author_uncertified"],
    developer,
  ])
    for (const workflow of [certified, other])
      assert.equal(publish(permissions, workflow), true, String(permissions));
  // Neither authoring right is a right to publish.
  for (const permissions of [
    ["read", "author"],
    ["read", "author", "author_uncertified"],
    ["read", "author_uncertified"],
  ])
    for (const workflow of [certified, other])
      assert.equal(publish(permissions, workflow), false, String(permissions));
});

test("a blank workflow needs both authoring rights", () => {
  // The wider right alone offers nothing: a draft started with it could not be edited.
  assert.deepEqual(authoringRights(["read", "author_uncertified"], other), {
    canAuthor: false,
    certifiedOnly: false,
    canPublish: false,
    canStart: false,
    offersBlank: false,
    offersCertified: false,
    canImport: false,
  });
  for (const workflow of [certified, other, null]) {
    const widerOnly = authoringRights(
      ["read", "author_uncertified", "publish"],
      workflow,
    );
    assert.equal(widerOnly.offersBlank, false);
    assert.equal(widerOnly.canStart, false);
    assert.equal(authoringRights(analyst, workflow).offersBlank, false);
    assert.equal(authoringRights(developer, workflow).offersBlank, true);
  }
});

test("only the pricing review is a certified type", () => {
  assert.equal(isCertifiedType(pricingReview), true);
  for (const id of [
    "service-brief",
    "finance-acr-demo-v2",
    "",
    undefined,
    null,
    7,
  ])
    assert.equal(isCertifiedType(id), false, String(id));
});

test("an import is judged by the workflow being imported", () => {
  const reason =
    "Your role can build certified workflow types only, so this workflow cannot be imported.";
  assert.equal(importRefusal(analyst, pricingReview), null);
  assert.equal(importRefusal(analyst, "service-brief"), reason);
  // A workflow that cannot be identified is not known to be certified.
  for (const id of [undefined, null, ""])
    assert.equal(importRefusal(analyst, id), reason, String(id));
  for (const id of [pricingReview, "service-brief"])
    assert.equal(importRefusal(developer, id), null, id);
  for (const permissions of [
    ["read"],
    ["read", "publish"],
    ["read", "author_uncertified"],
  ])
    for (const id of [pricingReview, "service-brief"])
      assert.equal(
        importRefusal(permissions, id),
        "Your role cannot import workflows.",
        String(permissions),
      );
});

test("the import itself refuses a workflow the person may not import, and sends nothing", async () => {
  const reason =
    "Your role can build certified workflow types only, so this workflow cannot be imported.";
  const refused = [
    [analyst, "service-brief", reason],
    // No workflow was checked, so it is not known to be a certified type.
    [analyst, undefined, reason],
    [["read", "publish"], pricingReview, "Your role cannot import workflows."],
    [
      ["read", "author_uncertified"],
      "service-brief",
      "Your role cannot import workflows.",
    ],
  ];
  for (const [permissions, id, message] of refused) {
    let sent = 0;
    await assert.rejects(
      importIfAllowed(permissions, id, async () => {
        sent += 1;
        return "imported";
      }),
      { message },
      `${permissions} ${id}`,
    );
    assert.equal(sent, 0, `nothing is sent for ${permissions} ${id}`);
  }
  // An import the person may make is sent once, and its answer is passed back.
  for (const [permissions, id] of [
    [analyst, pricingReview],
    [developer, pricingReview],
    [developer, "service-brief"],
  ]) {
    let sent = 0;
    assert.equal(
      await importIfAllowed(permissions, id, async () => {
        sent += 1;
        return "imported";
      }),
      "imported",
    );
    assert.equal(sent, 1, `${permissions} ${id}`);
  }
  // What the import itself fails with is passed on unchanged.
  await assert.rejects(
    importIfAllowed(developer, "service-brief", async () => {
      throw new Error("The server refused it.");
    }),
    { message: "The server refused it." },
  );
});

test("Python-owned and unresolved drafts stay inspectable without canvas edits", () => {
  for (const surface of ["python", "unresolved", "unknown"]) {
    for (const permissions of [analyst, developer]) {
      const access = authoringRights(permissions, { certified: true, surface });
      assert.equal(access.canPublish, false);
      assert.equal(access.canAuthor, false);
      assert.equal(access.canImport, true);
      assert.equal(access.canStart, true);
    }
  }
  assert.equal(authoringRights(analyst, { certified: true, surface: "canvas" }).canAuthor, true);
  assert.equal(authoringRights(analyst, { certified: false, surface: "canvas" }).canAuthor, false);
});
