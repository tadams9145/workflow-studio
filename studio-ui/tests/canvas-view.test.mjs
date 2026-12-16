import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  entryPoints: [new URL("../src/canvas-view.ts", import.meta.url).pathname],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const { openingView, revealView } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

// The pricing review as the server draws it: one row of six blocks, one branch block above.
const review = { x: 60, y: 60, width: 1683, height: 266 };
const pane = { width: 786, height: 520 };

test("a graph that fits at a readable size is left to the ordinary fit", () => {
  assert.equal(
    openingView({ x: 0, y: 0, width: 520, height: 300 }, pane, 0.7),
    null,
  );
  assert.equal(openingView(review, { width: 2600, height: 900 }, 0.7), null);
});

test("a graph too wide to read opens at its first block, at the floor", () => {
  const view = openingView(review, pane, 0.7);
  assert.equal(view.zoom, 0.7);
  // The first block's left edge sits inside the pane, past the padding.
  const left = review.x * view.zoom + view.x;
  assert.ok(left > 0 && left < 80, `left edge at ${left}`);
  // The row is centred on the axis where it fits.
  const top = review.y * view.zoom + view.y;
  const bottom = (review.y + review.height) * view.zoom + view.y;
  assert.ok(Math.abs(top - (pane.height - bottom)) < 1, `${top} and ${bottom}`);
});

test("a graph too tall to read opens at its top", () => {
  const tall = { x: 50, y: 0, width: 248, height: 2400 };
  const view = openingView(tall, pane, 0.7);
  assert.equal(view.zoom, 0.7);
  const top = tall.y * view.zoom + view.y;
  assert.ok(top > 0 && top < 60, `top edge at ${top}`);
});

test("nothing is computed before the pane or the graph has a size", () => {
  assert.equal(openingView(review, { width: 0, height: 0 }, 0.7), null);
  assert.equal(
    openingView({ x: 0, y: 0, width: 0, height: 0 }, pane, 0.7),
    null,
  );
});

test("a block already in view is left where it is", () => {
  const view = { x: 0, y: 0, zoom: 1 };
  assert.equal(
    revealView({ x: 100, y: 100, width: 248, height: 76 }, view, pane),
    null,
  );
});

test("a block off the right edge is brought just inside it, keeping the zoom", () => {
  const view = { x: 0, y: 0, zoom: 0.7 };
  const block = { x: 1495, y: 250, width: 248, height: 76 };
  const next = revealView(block, view, pane);
  assert.equal(next.zoom, 0.7);
  const right = (block.x + block.width) * next.zoom + next.x;
  assert.ok(
    right <= pane.width && right > pane.width - 60,
    `right at ${right}`,
  );
  assert.equal(next.y, view.y, "no vertical move when it already fits");
});

test("a block off the left or top edge is brought just inside it", () => {
  const view = { x: -900, y: -400, zoom: 1 };
  const block = { x: 60, y: 60, width: 248, height: 76 };
  const next = revealView(block, view, pane);
  const left = block.x * next.zoom + next.x;
  const top = block.y * next.zoom + next.y;
  assert.ok(left >= 0 && left < 60, `left at ${left}`);
  assert.ok(top >= 0 && top < 60, `top at ${top}`);
});

test("a block wider than the pane shows its start", () => {
  const view = { x: -500, y: 0, zoom: 1 };
  const block = { x: 0, y: 100, width: 1200, height: 76 };
  const next = revealView(block, view, pane);
  const left = block.x * next.zoom + next.x;
  assert.ok(left >= 0 && left < 60, `left at ${left}`);
});
