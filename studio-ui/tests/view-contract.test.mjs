import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { reachableViews, viewDeclarations } from "../src/views/view-contract.ts";

const frame = readFileSync(new URL("../src/WorkspaceFrame.tsx", import.meta.url), "utf8");
const route = readFileSync(new URL("../src/workspace-route.ts", import.meta.url), "utf8");

test("every view that exists today is declared, available, under its current label and hash", () => {
  const today = [...frame.matchAll(/\{ id: "([a-z]+)", label: "([^"]+)"/g)].map((m) => [m[1], m[2]]);
  // Lane 9D built the Releases view, lane 7E the Audit view and lane 7C the Access view.
  assert.deepEqual(today.map(([id]) => id), ["build", "history", "reviews", "contract", "releases", "audit", "access"]);
  for (const [id, label] of today) {
    const view = viewDeclarations.find((item) => item.id === id);
    assert.ok(view, id);
    assert.equal(view.label, label);
    assert.equal(view.available, true);
    assert.ok(route.includes(`"${view.hash}"`), `${id} hash ${view.hash}`);
  }
});

test("declarations are unique and every module lives under views/", () => {
  for (const key of ["id", "module", "hash"]) {
    const values = viewDeclarations.map((view) => view[key]);
    assert.equal(new Set(values).size, values.length, key);
  }
  for (const view of viewDeclarations) assert.match(view.module, /^views\/[A-Z][A-Za-z]+View\.tsx$/);
});

test("a view that is not built is never reachable, whatever rights are held", () => {
  const every = viewDeclarations.flatMap((view) => view.rights);
  const ids = reachableViews(every).map((view) => view.id);
  assert.deepEqual(ids, ["build", "history", "reviews", "contract", "releases", "audit", "access"]);
});

test("a reserved view stays unavailable until its module is implemented", () => {
  const existing = new Set([...frame.matchAll(/\{ id: "([a-z]+)", label:/g)].map((m) => m[1]));
  const reserved = viewDeclarations.filter((view) => !existing.has(view.id));
  for (const view of reserved) assert.ok(["releases", "audit", "access"].includes(view.id), view.id);
  for (const view of reserved) {
    const built = existsSync(new URL(`../src/${view.module}`, import.meta.url));
    if (!built) assert.equal(view.available, false, `${view.id} has no module yet`);
    if (view.available) assert.ok(existing.has(view.id), `${view.id} must be added to the workspace frame`);
  }
});

test("a built view that names rights needs one of them", () => {
  const gated = [{ ...viewDeclarations[4], available: true }];
  assert.deepEqual(reachableViews(["read"], gated), []);
  assert.equal(reachableViews(["activate"], gated).length, 1);
});
