// The version list on screen belongs to one workflow; another workflow's list is never shown.
import assert from "node:assert/strict";
import { test } from "node:test";
import * as status from "../src/version-status.ts";

test("versions held for one workflow are not shown for another, even before it is read", () => {
  const held = status.holdVersions("ticket-desk|lab:analyst", [{ id: "rel_1" }]);
  assert.deepEqual(status.heldVersions(held, "ticket-desk|lab:analyst"), [{ id: "rel_1" }]);
  assert.deepEqual(status.heldVersions(held, "ticket-broken|lab:analyst"), []);
  assert.deepEqual(status.heldVersions(held, "ticket-desk|lab:reviewer"), []);
  assert.deepEqual(status.heldVersions(status.holdVersions("", []), ""), []);
});

test("the key of a version list names the workflow, and the person where one is given", () => {
  assert.equal(status.versionsKey("finance-acr-demo-v1"), "finance-acr-demo-v1|");
  assert.equal(status.versionsKey("ticket-desk", "lab:analyst"), "ticket-desk|lab:analyst");
});
