// The list pages share one header (the page's only h1, one muted line, its actions), page tabs
// draw an underline, and every run state names the tone its status dot takes.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export { PageHeader } from "./src/components/PageHeader.tsx";
      export { Tabs, TabsList, TabsTrigger } from "./src/components/ui/tabs.tsx";
      export { runStates } from "./src/common/run-status.ts";
      export { createElement as h, createRef } from "react";
      export { renderToStaticMarkup } from "react-dom/server.node";
    `,
    resolveDir: root,
    loader: "tsx",
  },
  absWorkingDir: root,
  tsconfig: `${root}tsconfig.json`,
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  loader: { ".css": "empty" },
  define: { "process.env.NODE_ENV": '"production"' },
  logLevel: "silent",
  external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);
const source = (path) =>
  readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

test("the page header holds the page's only h1, one muted line and its actions", () => {
  const markup = ui.renderToStaticMarkup(
    ui.h(ui.PageHeader, {
      id: "history-heading",
      tabIndex: -1,
      title: "Run history",
      description: "Inspect runs without querying their sources again.",
      actions: ui.h("button", { type: "button" }, "Refresh"),
    }),
  );
  assert.equal(markup.match(/<h1/g)?.length, 1, markup);
  assert.match(markup, /<h1 id="history-heading" tabindex="-1">Run history<\/h1>/);
  assert.match(
    markup,
    /<p class="page-header-description">Inspect runs without querying their sources again\.<\/p>/,
  );
  assert.match(
    markup,
    /<div class="page-header-actions"><button type="button">Refresh<\/button><\/div>/,
  );
  // The title, its line and the actions keep that order, so Tab order follows reading order.
  const order = ["<h1", "page-header-description", "page-header-actions"].map(
    (part) => markup.indexOf(part),
  );
  assert.deepEqual([...order].sort((a, b) => a - b), order);

  // Without a line or actions it draws neither, and adds no empty element.
  const bare = ui.renderToStaticMarkup(
    ui.h(ui.PageHeader, { title: "Releases" }),
  );
  assert.equal(bare.includes("<p"), false, bare);
  assert.equal(bare.includes("page-header-actions"), false, bare);
  assert.match(bare, /<h1>Releases<\/h1>/);
});

test("the page header gives its ref to the h1, which views focus on navigation", () => {
  const ref = ui.createRef();
  assert.equal(typeof ui.PageHeader.render, "function", "a forwardRef component");
  const found = [];
  const walk = (node) => {
    if (Array.isArray(node)) return node.forEach(walk);
    if (!node || typeof node !== "object") return;
    if (node.type === "h1") found.push(node);
    walk(node.props?.children);
  };
  walk(ui.PageHeader.render({ title: "Audit record", id: "audit-heading" }, ref));
  assert.equal(found.length, 1);
  assert.equal(found[0].props.ref, ref);
  assert.equal(found[0].props.id, "audit-heading");
});

test("each list page and API & SDK open with the shared header", () => {
  const views = {
    "views/RunHistoryView.tsx": /<PageHeader\s[^>]*ref=\{historyHeading\}[^>]*id="history-heading"[^>]*tabIndex=\{-1\}/s,
    "ReviewInbox.tsx": /<PageHeader\s[^>]*title="Review inbox"/s,
    "views/ReleasesView.tsx": /<PageHeader\s[^>]*id="releases-heading"/s,
    "views/AuditView.tsx": /<PageHeader\s[^>]*ref=\{heading\}[^>]*id="audit-heading"[^>]*tabIndex=\{-1\}/s,
    "views/AccessView.tsx": /<PageHeader\s[^>]*id="access-heading"/s,
    "views/ApiSdkView.tsx": /<PageHeader\s[^>]*id="contract-heading"/s,
  };
  for (const [path, header] of Object.entries(views)) {
    const text = source(path);
    assert.match(text, header, path);
    assert.match(text, /from "@\/components\/PageHeader"/, path);
  }
});

test("page tabs can draw an underline and keep their roles", () => {
  const render = (variant) =>
    ui.renderToStaticMarkup(
      ui.h(
        ui.Tabs,
        { defaultValue: "Python" },
        ui.h(
          ui.TabsList,
          { "aria-label": "SDK language", variant },
          ui.h(ui.TabsTrigger, { value: "Python" }, "Python"),
          ui.h(ui.TabsTrigger, { value: "TypeScript" }, "TypeScript"),
        ),
      ),
    );
  const underline = render("underline");
  assert.match(underline, /role="tablist"[^>]*data-variant="underline"|data-variant="underline"[^>]*role="tablist"/);
  assert.match(underline, /class="[^"]*studio-tabs-underline/);
  assert.equal(underline.match(/role="tab"/g)?.length, 2);
  assert.match(underline, />Python<\/button>/);
  // The default keeps today's segmented look.
  const segmented = render(undefined);
  assert.equal(segmented.includes("studio-tabs-underline"), false);
  assert.match(segmented, /data-variant="segmented"/);
});

test("every run state names the tone of its status dot", () => {
  assert.deepEqual(
    Object.fromEntries(
      Object.entries(ui.runStates).map(([state, { tone }]) => [state, tone]),
    ),
    {
      completed: "success",
      blocked: "attention",
      queued: "neutral",
      running: "neutral",
      recovering: "neutral",
      awaiting_review: "attention",
      rejected: "danger",
    },
  );
  // Run history puts the tone on the status word itself, never on a new child.
  assert.match(
    source("views/RunHistoryView.tsx"),
    /<span className="status-word" data-tone=\{tone\}>\{label\}<\/span>/,
  );
});
