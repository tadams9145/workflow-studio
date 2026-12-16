import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export { default as Builder } from "./src/views/BuilderView.tsx";
      export { default as Contract } from "./src/views/ApiSdkView.tsx";
      export { SdkExamples } from "./src/SdkExamples.tsx";
      export { authoringRights } from "./src/authoring-rights.ts";
      export { typedPanels } from "./src/type-builder.ts";
      export { createElement as h } from "react";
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
  external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
  // The panels load their data after mount. Observe the rights Builder gives
  // them without a browser, a network connection or a second copy of React.
  plugins: [
    {
      name: "builder-panels",
      setup(build) {
        build.onResolve({ filter: /^(?:@\/Pricing|\.\/builder\/)/ }, (args) => {
          if (!args.importer.endsWith("/views/BuilderView.tsx")) return;
          return { path: args.path.split("/").at(-1), namespace: "panel" };
        });
        build.onLoad({ filter: /.*/, namespace: "panel" }, ({ path }) => ({
          contents: `export function ${path}(props) {
          props.api?.("${path}", props);
          return "${path}";
        }`,
        }));
      },
    },
  ],
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const analyst = ["read", "author", "publish"];
const ruleOwner = ["read", "author_rule"];
const developer = [...analyst, "author_rule", "author_uncertified", "submit"];

function workspace(surface, permissions, logic = false) {
  const spec = {
    id: logic ? "test-rules" : "finance-acr-demo-v1",
    name: logic ? "Rule qualification" : "Pricing review",
    inputs: [],
    example_input: {},
    ...(logic ? { schema_version: 4, logic_definitions: { pinned: {} } } : {}),
  };
  const draft = { spec, revision: 5, authoring_surface: surface };
  const rights = ui.authoringRights(permissions, { certified: true, surface });
  return {
    draft,
    spec,
    rights,
    identity: { subject: "test", permissions },
    canAuthor: rights.canAuthor,
    canSubmit: permissions.includes("submit"),
    canActivate: permissions.includes("activate"),
    workflows: [draft],
    busy: "",
    dirty: false,
  };
}

function builder(surface, permissions) {
  const panels = {};
  const props = workspace(surface, permissions);
  const html = ui.renderToStaticMarkup(
    ui.h(ui.Builder, {
      ...props,
      api: (name, panel) => {
        panels[name] = panel;
      },
      isPricing: true,
      typedShown: ui.typedPanels(props),
      heldWork: { slot: () => ({}) },
      pricingVersions: {
        versions: [],
        listed: true,
        panel: props.canActivate ? {} : null,
      },
    }),
  );
  return { panels, html };
}

test("read-only legacy pricing retains the saved definition and case evidence", () => {
  for (const surface of ["python", "unresolved"]) {
    const { panels, html } = builder(surface, analyst);
    assert.match(html, /PricingCanvas/);
    assert.match(html, /PricingCases/);
    assert.doesNotMatch(html, /Steps to a submitted version|BuilderRunPanel/);
    assert.equal(panels.PricingCanvas.editable, false);
    assert.equal(panels.PricingCanvas.onSave, undefined);
    assert.equal(panels.PricingCases.workflowId, "finance-acr-demo-v1");
    assert.equal(panels.PricingCases.revision, 5);
    assert.equal(panels.PricingCases.canAuthor, false);
    assert.equal(panels.PricingCases.canPublish, false);
    assert.equal(panels.PricingCases.held, undefined);
  }
});

test("legacy pricing keeps author actions on canvas and independent roles elsewhere", () => {
  const { panels, html } = builder("canvas", analyst);
  assert.match(html, /Steps to a submitted version/);
  assert.equal(panels.PricingCanvas.editable, true);
  assert.equal(typeof panels.PricingCanvas.onSave, "function");
  assert.equal(panels.PricingCases.canAuthor, true);
  assert.equal(panels.PricingCases.canPublish, true);
  assert.ok(panels.PricingCases.held);
  const mixed = builder("python", [...developer, "activate"]).panels;
  assert.equal(mixed.PricingCases.canPublish, false);
  assert.equal(mixed.PricingRequester.canSubmit, true);
  assert.equal(mixed.PricingRelease.canActivate, true);
});

test("requesters and release owners keep their own pricing panels", () => {
  const { panels } = builder("python", ["read", "submit", "activate"]);
  assert.equal(panels.PricingCanvas, undefined);
  assert.equal(panels.PricingCases, undefined);
  assert.equal(panels.PricingRequester.canSubmit, true);
  assert.equal(panels.PricingRelease.canActivate, true);
});

test("qualification needs both a canvas-owned draft and the separate rule right", () => {
  for (const permissions of [developer, analyst, ruleOwner]) {
    for (const surface of ["canvas", "python", "unresolved", undefined]) {
      const html = ui.renderToStaticMarkup(
        ui.h(ui.Contract, {
          ...workspace(surface, permissions, true),
          active: true,
          importText: "",
        }),
      );
      assert.equal(
        html.includes("Qualify pinned rules"),
        surface === "canvas" && permissions.includes("author_rule"),
        `${surface} ${permissions}`,
      );
      assert.match(html, /Export workflow bundle/);
    }
  }
});

function examples(surface, spec = { id: "help-desk" }, revision = 3) {
  return ui.renderToStaticMarkup(
    ui.h(ui.SdkExamples, {
      draft: { spec, revision, authoring_surface: surface },
      currentRelease: {
        id: "rel_" + "1".repeat(24),
        workflow_id: spec.id,
        version: 2,
      },
      dirty: false,
    }),
  );
}

test("the SDK only offers a same-ID write example for drafts it can edit", () => {
  for (const surface of ["canvas", "unresolved", undefined, "python"]) {
    const html = examples(surface);
    assert.equal(
      html.includes("client.save(spec, revision=3)"),
      surface === "python",
    );
    assert.equal(html.includes("client.publish("), surface === "python");
    assert.match(html, /client.submit_run\(/);
    assert.match(html, /Starter and test commands/);
  }
  assert.match(examples("canvas"), /Edit this workflow in Builder/);
  assert.match(examples("unresolved"), /confirm the original editor/);
  assert.doesNotMatch(examples(undefined, { id: "new" }, 0), /client\.save\(/);
});

test("saving a certified draft requires new case evidence before submission", () => {
  const typed = {
    id: "test-pricing",
    certified_type: { id: "pricing-review", version: 2 },
  };
  for (const spec of [typed, { id: "finance-acr-demo-v1" }]) {
    const html = examples("python", spec);
    assert.doesNotMatch(html, /client\.publish\(/);
    assert.match(html, /confirm the summary/);
  }
});
