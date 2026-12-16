import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/active-release";
      export * from "./src/common/list-paging";
      export * from "./src/common/draft-pages";
      export * from "./src/common/version-pages";
      export { LoadMore } from "./src/common/LoadMore";
      export { PricingV2Inbox } from "./src/PricingV2Inbox";
      export { createElement as h } from "react";
      export { renderToStaticMarkup as render } from "react-dom/server.node";
    `,
    resolveDir: root,
    loader: "tsx",
  },
  absWorkingDir: root,
  tsconfig: "tsconfig.json",
  loader: { ".css": "empty" },
  define: { "process.env.NODE_ENV": '"production"' },
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const {
  currentRelease,
  releaseForRun,
  readListPage,
  reviewListPath,
  draftPage,
  initialDrafts,
  loadVersions,
  listAccessRefused,
  LoadMore,
  PricingV2Inbox,
  h,
  render,
} = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

test("attention controls appear only for reviewers and continuations have a distinct label", () => {
  const inbox = (canReview) =>
    render(h(PricingV2Inbox, { canReview, busy: "" }));
  assert.equal(inbox(false), "");
  assert.match(inbox(true), /type="checkbox".*Needs attention/);
  const button = (load) =>
    render(
      h(LoadMore, { label: "Load more pricing reviews", load, disabled: true }),
    );
  assert.equal(button(undefined), "");
  assert.match(
    button(() => {}),
    /disabled="".*Load more pricing reviews/,
  );
  for (const statusCode of [401, 403, 422])
    assert.equal(listAccessRefused({ statusCode }), true);
  assert.equal(listAccessRefused({ statusCode: 503 }), false);
});

test("the current release comes from one workflow lookup and must match", async () => {
  const current = {
    workflow_id: "service",
    status: "active",
    id: "rel_abc",
    version: 2,
  };
  const direct = async (path) => {
    assert.equal(path, "/workflows/service/current-release");
    return current;
  };
  assert.deepEqual(await currentRelease(direct, "service"), current);
  assert.equal(await currentRelease(async () => null, "service"), null);
  await assert.rejects(currentRelease(async () => current, "other"));
  await assert.rejects(
    currentRelease(async () => ({ ...current, status: "retired" }), "service"),
  );
  await assert.rejects(
    currentRelease(async () => {
      throw Error("offline");
    }, "service"),
    /offline/,
  );
});

test("Needs attention is carried to the server on every continuation", async () => {
  for (const path of [
    "/reviews",
    "/review-status",
    "/pricing-review/v2/inbox",
  ]) {
    const route = reviewListPath(path, "attention");
    await readListPage(
      async (url) => {
        const read = new URL(url, "http://localhost");
        assert.equal(read.pathname, path);
        assert.equal(read.searchParams.get("needs_attention"), "true");
        assert.equal(read.searchParams.get("limit"), "50");
        assert.equal(read.searchParams.get("cursor"), "older");
        return { items: [], next_cursor: "oldest" };
      },
      route,
      "older",
    );
    assert.equal(reviewListPath(path, "all"), path);
  }
});

test("a recovered draft beyond the first page is read directly with the lossless decoder", async () => {
  const paths = [];
  const api = async (path, method, body, decode) => {
    assert.equal(method, "GET");
    assert.equal(body, undefined);
    paths.push(path);
    if (path === "/workflows/absent") throw { statusCode: 404 };
    if (path === "/workflows/old")
      return decode('{"spec":{"id":"old"},"revision":7}');
    return decode(
      path.includes("cursor=")
        ? '{"items":[{"spec":{"id":"older"}}],"next_cursor":null}'
        : '{"items":[{"spec":{"id":"new"}}],"next_cursor":"past"}',
    );
  };
  const initial = await initialDrafts(api, ["new", "old", "old", "", "absent"]);
  assert.deepEqual(
    initial.items.map((item) => item.spec.id),
    ["new", "old"],
  );
  const next = await draftPage(api, initial.next_cursor);
  assert.equal(next.items[0].spec.id, "older");
  assert.deepEqual(paths, [
    "/workflows?limit=50",
    "/workflows/old",
    "/workflows/absent",
    "/workflows?limit=50&cursor=past",
  ]);
  await assert.rejects(
    initialDrafts(
      async (path, ...args) => {
        if (path === "/workflows/old") throw new Error("offline");
        return api(path, ...args);
      },
      ["old"],
    ),
    /offline/,
  );
});

test("a historical release is looked up by ID, including on a legacy array server", async () => {
  const row = { id: "rel_old", workflow_id: "mine", version: 1 };
  assert.equal(
    await releaseForRun(
      async (path) => {
        assert.equal(path, "/releases/rel_old");
        return row;
      },
      "mine",
      "rel_old",
    ),
    "rel_old",
  );
  assert.equal(
    await releaseForRun(async () => row, "another", "rel_old"),
    undefined,
  );
  assert.equal(
    await releaseForRun(
      async (path) => {
        if (path === "/releases/rel_old") throw { statusCode: 404 };
        assert.equal(path, "/releases?workflow_id=mine&limit=50");
        return [row];
      },
      "mine",
      "rel_old",
    ),
    "rel_old",
  );
  await assert.rejects(
    releaseForRun(
      async () => {
        throw Error("offline");
      },
      "mine",
      "rel_old",
    ),
    /offline/,
  );
});

test("older active versions stay named throughout lifecycle continuation", async () => {
  const base = { current: "old", current_version: 1, workflow_id: "mine" };
  const first = await loadVersions(async (path) => {
    assert.equal(path, "/workflows/mine/versions?limit=50");
    return {
      ...base,
      items: [{ release_id: "new", version: 2 }],
      next_cursor: "more",
    };
  }, "mine");
  assert.equal(first.currentVersion, 1);
  const last = await loadVersions(
    async (path) => {
      assert.equal(path, "/workflows/mine/versions?limit=50&cursor=more");
      return {
        ...base,
        items: [{ release_id: "old", version: 1 }],
        next_cursor: null,
      };
    },
    "mine",
    first,
  );
  assert.equal(last.current, "old");
  assert.equal(last.cursor, null);
  assert.deepEqual(
    last.versions.map((entry) => entry.release_id),
    ["new", "old"],
  );
  await assert.rejects(loadVersions(async () => base, "another", first));
  await assert.rejects(
    loadVersions(
      async () => ({ ...base, items: [], next_cursor: "more" }),
      "mine",
      first,
    ),
  );
});

test("oversized and repeating pages fail and legacy servers cannot mark every row overdue", async () => {
  await assert.rejects(
    readListPage(
      async () => ({ items: Array(51).fill({}), next_cursor: null }),
      "/runs",
    ),
  );
  await assert.rejects(
    readListPage(
      async () => ({ items: [], next_cursor: "same" }),
      "/runs",
      "same",
    ),
  );
  await assert.rejects(
    readListPage(
      async () => [{ status: "pending" }],
      "/reviews?needs_attention=true",
    ),
  );
  const scoped = await readListPage(
    async () => [{ workflow_id: "other" }, { workflow_id: "mine" }],
    "/releases?workflow_id=mine",
  );
  assert.deepEqual(scoped.items, [{ workflow_id: "mine" }]);
});
