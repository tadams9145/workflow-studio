import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  entryPoints: [new URL("../src/sidebar.ts", import.meta.url).pathname],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const { SIDEBAR_KEY, readSidebarCollapsed, storeSidebarCollapsed } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

function memoryStore(initial = {}) {
  const items = new Map(Object.entries(initial));
  return {
    items,
    getItem: (key) => (items.has(key) ? items.get(key) : null),
    setItem: (key, value) => items.set(key, String(value)),
    removeItem: (key) => items.delete(key),
  };
}

const throwing = {
  getItem() {
    throw new Error("blocked");
  },
  setItem() {
    throw new Error("blocked");
  },
  removeItem() {
    throw new Error("blocked");
  },
};

test("the sidebar is expanded unless a person collapsed it", () => {
  assert.equal(SIDEBAR_KEY, "workflow-studio.sidebar");
  assert.equal(readSidebarCollapsed(memoryStore()), false);
  assert.equal(readSidebarCollapsed(memoryStore({ [SIDEBAR_KEY]: "collapsed" })), true);
  assert.equal(readSidebarCollapsed(memoryStore({ [SIDEBAR_KEY]: "expanded" })), false);
  assert.equal(readSidebarCollapsed(undefined), false);
  assert.equal(readSidebarCollapsed(throwing), false);
});

test("only a collapsed sidebar is stored; expanding removes the key", () => {
  const store = memoryStore();
  storeSidebarCollapsed(store, true);
  assert.deepEqual([...store.items], [[SIDEBAR_KEY, "collapsed"]]);
  storeSidebarCollapsed(store, false);
  assert.deepEqual([...store.items], []);
  // Blocked storage changes nothing and does not throw.
  storeSidebarCollapsed(throwing, true);
  storeSidebarCollapsed(undefined, false);
});
