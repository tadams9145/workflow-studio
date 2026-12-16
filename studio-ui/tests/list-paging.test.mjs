import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: 'export * from "./src/common/list-paging";',
    resolveDir: new URL("..", import.meta.url).pathname,
    loader: "ts",
  },
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  logLevel: "silent",
});
const { appendListItems, readListPage, nextListCursor } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

test("paging sends the existing filter and an opaque cursor without interpreting it", async () => {
  const cursor = "opaque_/+==?&";
  const items = [{ id: "older" }];
  const result = await readListPage(
    async (path) => {
      const url = new URL(path, "http://127.0.0.1");
      assert.equal(url.pathname, "/runs");
      assert.equal(url.searchParams.get("status"), "completed");
      assert.equal(url.searchParams.get("limit"), "50");
      assert.equal(url.searchParams.get("cursor"), cursor);
      return { items, next_cursor: null };
    },
    "/runs?status=completed",
    cursor,
  );
  assert.deepEqual(result, { items, next_cursor: null });
});

test("a legacy array has no continuation", async () => {
  const items = [{ id: "legacy" }];
  assert.deepEqual(await readListPage(async () => items, "/runs"), {
    items,
    next_cursor: null,
  });
});

test("a legacy server that ignores status filtering still shows the selected status", async () => {
  const blocked = { id: "legacy-blocked", status: "blocked" };
  const other = { id: "legacy-complete", status: "completed" };
  assert.deepEqual(
    await readListPage(async () => [blocked, other], "/runs?status=blocked"),
    { items: [blocked], next_cursor: null },
  );
});

test("duplicate rows and looping cursors never extend or repeat already loaded pages", () => {
  const first = { id: "same", status: "new" };
  const next = { id: "older" };
  assert.deepEqual(
    appendListItems(
      [first],
      [{ id: "same", status: "old" }, next, next],
      (row) => row.id,
    ),
    [first, next],
  );
  assert.equal(nextListCursor("seen", new Set(["seen"])), null);
  assert.equal(nextListCursor("next", new Set(["seen"])), "next");
});
