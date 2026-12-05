// Every expectation in the case editor, text or choice, is required and points to its refusal.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export { TypeCaseRow } from "./src/TypeCases.tsx";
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
  logLevel: "silent",
  external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const type = {
  definition: { id: "ticket-review", label: "Ticket review", roles: [] },
  form: [{ name: "age_minutes", label: "Age in minutes", kind: "text", default: "10", choices: [] }],
  observed: [
    { name: "queue", label: "Queue", path: ["queue"], choices: [] },
    {
      name: "tier",
      label: "Tier",
      path: ["tier"],
      choices: [
        { value: "gold", label: "Gold" },
        { value: "standard", label: "Standard" },
      ],
    },
  ],
};
const item = {
  name: "case-1",
  form: { age_minutes: "5" },
  inputs: null,
  action: "approve",
  expected_outcome: "approved",
  expected: {},
};
const words = "Case “case-1” needs expected values for queue, tier.";
const render = (refusals) =>
  ui.renderToStaticMarkup(
    ui.h(ui.TypeCaseRow, {
      item,
      index: 0,
      type,
      disabled: false,
      canRemove: false,
      onChange: () => {},
      onRemove: () => {},
      refusals,
    }),
  );
/** The attributes of the element whose id or aria-label matches. */
const element = (html, pattern) => {
  const found = html.match(new RegExp(`<[^>]*${pattern}[^>]*>`));
  assert.ok(found, `no element matching ${pattern}`);
  return found[0];
};

test("a choice expectation is required like a text one", () => {
  const html = render(new Map());
  const text = element(html, 'id="type-case-0-expected-queue"');
  const choice = element(html, 'aria-label="Expected tier"');
  for (const control of [text, choice]) {
    assert.match(control, /aria-required="true"/);
    assert.doesNotMatch(control, /aria-invalid="true"/);
  }
});

test("a refusal naming a choice field is shown beside it and linked to it", () => {
  const html = render(new Map([["0:queue", words], ["0:tier", words]]));
  const text = element(html, 'id="type-case-0-expected-queue"');
  const choice = element(html, 'aria-label="Expected tier"');
  for (const [control, field] of [[text, "queue"], [choice, "tier"]]) {
    assert.match(control, /aria-invalid="true"/);
    assert.match(control, new RegExp(`aria-describedby="type-case-0-expected-${field}-refusal"`));
    assert.match(html, new RegExp(`id="type-case-0-expected-${field}-refusal"[^>]*>${words}<`));
  }
});
