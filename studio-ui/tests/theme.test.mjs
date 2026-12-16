import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  entryPoints: [new URL("../src/theme.ts", import.meta.url).pathname],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const { THEME_KEY, readThemeChoice, storeThemeChoice, themeAttribute, applyThemeChoice } =
  await import(`data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`);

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

test("the theme is dark unless a person chose light or the system's setting", () => {
  assert.equal(readThemeChoice(memoryStore()), "dark");
  assert.equal(readThemeChoice(memoryStore({ [THEME_KEY]: "light" })), "light");
  assert.equal(readThemeChoice(memoryStore({ [THEME_KEY]: "system" })), "system");
  assert.equal(readThemeChoice(memoryStore({ [THEME_KEY]: "sepia" })), "dark");
  assert.equal(readThemeChoice(undefined), "dark");
  assert.equal(readThemeChoice(throwing), "dark");
});

test("choosing dark leaves browser storage empty; light and system are remembered", () => {
  const store = memoryStore();
  storeThemeChoice(store, "light");
  assert.deepEqual([...store.items], [[THEME_KEY, "light"]]);
  storeThemeChoice(store, "system");
  assert.deepEqual([...store.items], [[THEME_KEY, "system"]]);
  storeThemeChoice(store, "dark");
  assert.deepEqual([...store.items], []);
  assert.doesNotThrow(() => storeThemeChoice(throwing, "light"));
  assert.doesNotThrow(() => storeThemeChoice(undefined, "light"));
});

test("the page root carries no theme for dark and names light or system otherwise", () => {
  assert.equal(themeAttribute("dark"), undefined);
  assert.equal(themeAttribute("light"), "light");
  assert.equal(themeAttribute("system"), "system");
  const root = { dataset: {} };
  applyThemeChoice(root, "light");
  assert.deepEqual(root.dataset, { theme: "light" });
  applyThemeChoice(root, "system");
  assert.deepEqual(root.dataset, { theme: "system" });
  applyThemeChoice(root, "dark");
  assert.deepEqual(root.dataset, {});
});
