import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export { PricingEvidence } from "./src/PricingEvidence.tsx";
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
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const proposal = (id, page, price) => ({
  proposal_id: id,
  price,
  currency: "USD",
  where: { attachment_id: "file", page },
});
const requested = {
  line_id: "A",
  item: "Widget",
  status: "differs",
  source: { requested_price: "100.00", currency: "USD" },
  extracted: [proposal(0, 1, "100.00"), proposal(1, 2, "105.00")],
};
const extra = {
  line_id: null,
  item: "Other",
  source: null,
  status: "not-on-request",
  extracted: [proposal(2, 4, "119.00")],
};
const finding = {
  id: "document.unrequested-item",
  rule_version: "pricing-guideline/document.unrequested-item@1",
  class: "ai-assisted",
  label: "Unrequested item",
  lines: [],
  source_fields: ["item"],
  proposal_ids: [2],
  route: "return-to-preparer",
};
function render(record, comparison = [requested, extra]) {
  const packet = {
    run: { status: "in_review" },
    freshness: { state: "current" },
    request: { request_id: "demo", resubmission: 0 },
    digest: "a".repeat(64),
    route: { id: "return-to-preparer" },
    approval_level: "standard",
    attachments: [{ attachment_id: "file", name: "Offer.pdf" }],
    findings: [record],
    comparison,
  };
  return ui.renderToStaticMarkup(ui.h(ui.PricingEvidence, { packet }));
}
const findings = (html) => html.split("</ol>")[0];

test("an extra item links only to its actual document location", () => {
  const html = render(finding);
  assert.doesNotMatch(findings(html), /Line A|Widget|100.00|105.00/);
  assert.match(findings(html), /Other · 119.00 USD · Offer.pdf, page 4/);
  const id = findings(html).match(/aria-controls="([^"]+)"/)[1];
  assert.match(
    html,
    new RegExp(
      `<div id="${id}"[^>]*tabindex="-1"[^>]*>119.00 USD · Offer.pdf, page 4`,
      "i",
    ),
  );
});

test("a rule triggered by one of several proposals links only to that location", () => {
  const html = render({
    ...finding,
    id: "document.price-differs",
    rule_version: "guideline@1/document.price-differs",
    lines: ["A"],
    source_fields: ["requested_price"],
    proposal_ids: [1],
  });
  assert.match(findings(html), /Line A · Widget · 100.00 USD/);
  assert.match(findings(html), /Widget · 105.00 USD · Offer.pdf, page 2/);
  assert.doesNotMatch(findings(html), /page 1|page 4/);
});

test("missing, ambiguous and inconsistent links cannot pick a document or unrelated line", () => {
  const historical = { ...finding, lines: ["A"], proposal_ids: undefined };
  for (const html of [
    render(historical),
    render({ ...finding, proposal_ids: [1] }),
    render(finding, [extra, extra]),
  ]) {
    assert.doesNotMatch(findings(html), /aria-controls|Line A|Offer.pdf/);
    assert.match(findings(html), /Document evidence unavailable/);
  }
});

test("an ambiguous proposal is visible without saying the item was not requested", () => {
  const html = render({ ...finding, proposal_ids: [] }, [
    { ...extra, status: "not-verified" },
  ]);
  assert.match(html, /No unique request line/);
  assert.match(html, /Offer.pdf, page 4/);
  assert.doesNotMatch(html, /Not on the request|Matches the request/);
});

test("the local aggregate check can link an extra proposal without inventing a line", () => {
  const html = render({
    ...finding,
    id: "document.price-differs",
    rule_version: "pricing-guideline/document.price-differs@1",
  });
  assert.match(findings(html), /Other · 119.00 USD · Offer.pdf, page 4/);
  assert.doesNotMatch(findings(html), /Line A/);
});
