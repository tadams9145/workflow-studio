import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import * as access from "../src/access-view.ts";
import { reachableViews, viewDeclarations } from "../src/views/view-contract.ts";
import { parseWorkspaceRoute, workspaceHash } from "../src/workspace-route.ts";

const OID = "0c4f1a52-7d3e-4b8a-9f21-5e6d7c8b9a01";

test("the Access view is built, declared, routed, and shown only to a release owner", () => {
  const view = viewDeclarations.find((item) => item.id === "access");
  assert.equal(view.available, true);
  assert.deepEqual(view.rights, ["manage_releases"]);
  assert.ok(readFileSync(new URL(`../src/${view.module}`, import.meta.url), "utf8").length > 0);
  assert.deepEqual(parseWorkspaceRoute("#/access"), { view: "access" });
  assert.equal(workspaceHash({ view: "access" }), "#/access");
  const ids = (rights) => reachableViews(rights).map((item) => item.id);
  assert.ok(ids(["read", "approve_tool", "activate", "manage_releases"]).includes("access"));
  for (const rights of [
    ["read"],
    ["read", "author", "publish"],
    ["read", "review"],
    ["read", "submit"],
    ["read", "read_audit", "read_evidence"], // an Auditor
    [],
  ]) {
    assert.ok(!ids(rights).includes("access"), rights.join(","));
  }
});

test("object IDs are checked before anything is sent; local role IDs only locally", () => {
  assert.deepEqual(access.parseSubject(` ${OID.toUpperCase()} `, false), { ok: true, value: OID });
  assert.equal(access.parseSubject("requester", false).ok, false);
  assert.deepEqual(access.parseSubject("requester", true), { ok: true, value: "requester" });
  for (const bad of ["", "Not An Id", "a/b", "x".repeat(80)]) {
    assert.equal(access.parseSubject(bad, true).ok, false, bad);
  }
});

test("scope values are all, or named values the server can take", () => {
  assert.deepEqual(access.parseScopeValues("ignored", true), { ok: true, value: ["*"] });
  assert.deepEqual(access.parseScopeValues("demo, north demo", false), {
    ok: true,
    value: ["DEMO", "NORTH"],
  });
  assert.equal(access.parseScopeValues("  ", false).ok, false);
  assert.equal(access.parseScopeValues("bad value!", false).ok, false);
});

test("stored grants distinguish offered and withdrawn values, including all values", () => {
  const offered = { id: "example", scope: "division", values: ["DEMO", "NORTH"] };
  const describe = (values, kind) =>
    access.describeGrantValues({ type_id: "example", scope: "division", values }, kind);
  assert.equal(describe(["*"], offered), "All");
  assert.equal(describe(["DEMO", "NORTH"], offered), "DEMO, NORTH");
  assert.equal(describe(["DEMO", "OLD"], offered), "DEMO, OLD (unavailable)");
  assert.equal(describe(["DEMO"], undefined), "DEMO (unavailable)");
  assert.equal(describe(["*"], undefined), "All (unavailable)");
  assert.equal(describe(["*"], { ...offered, values: [] }), "All (unavailable)");
  assert.equal(describe(["DEMO"], { ...offered, scope: "region" }), "DEMO (unavailable)");
  assert.equal(describe(["DEMO"], { ...offered, id: "other" }), "DEMO (unavailable)");
});

test("an application needs an object ID, a display name and its workflows", () => {
  const ok = access.parseApplication(OID, " Synthetic caller ", "pricing-review, other-flow");
  assert.deepEqual(ok, {
    ok: true,
    value: {
      objectId: OID,
      body: { display_name: "Synthetic caller", workflow_ids: ["pricing-review", "other-flow"] },
    },
  });
  assert.equal(access.parseApplication("requester", "x", "a").ok, false);
  assert.equal(access.parseApplication(OID, "", "a").ok, false);
  assert.equal(access.parseApplication(OID, "x", "").ok, false);
  assert.equal(access.parseApplication(OID, "x", "Bad Flow").ok, false);
});

test("paths name the server's access routes, encoded", () => {
  assert.equal(access.accessPaths.grant("pricing-review", OID), `/access/scope-grants/pricing-review/${OID}`);
  assert.equal(access.accessPaths.block("a b"), "/access/blocks/a%20b");
  assert.equal(access.accessPaths.application(OID), `/access/applications/${OID}`);
});
