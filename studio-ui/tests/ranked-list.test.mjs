// A list a rule recorded with ranks is shown in that recorded order; nothing is re-ranked.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/ranked-list.ts";
      export { savedFields } from "./src/type-run.ts";
    `,
    resolveDir: root,
    loader: "ts",
  },
  absWorkingDir: root,
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  logLevel: "silent",
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const recorded = [
  { abs_change: 600, product_key: "AO-102", rank: 1, volume_change: -600 },
  { abs_change: 200, product_key: "AO-103", rank: 10, volume_change: 200 },
  { abs_change: 410, product_key: "AO-105", rank: 3, volume_change: -410 },
  { abs_change: 600, product_key: "AO-106", rank: 2, volume_change: 600 },
];

test("a list whose entries carry distinct whole ranks is read in that recorded order", () => {
  const before = JSON.stringify(recorded);
  const ranked = ui.inRecordedRank(recorded);
  assert.deepEqual(
    ranked.map((row) => [row.rank, row.product_key]),
    [
      [1, "AO-102"],
      [2, "AO-106"],
      [3, "AO-105"],
      [10, "AO-103"],
    ],
  );
  // The value as recorded is left exactly as it was.
  assert.equal(JSON.stringify(recorded), before);
  assert.deepEqual(ui.rankedColumns(ranked), [
    "rank",
    "abs_change",
    "product_key",
    "volume_change",
  ]);
  assert.equal(ui.rankedCell({ a: 1 }), '{"a":1}');
  assert.equal(ui.rankedCell(-600), "-600");
  assert.equal(ui.rankedCell(null), "null");
});

test("anything else is not a ranked list and keeps its own order", () => {
  for (const value of [
    [],
    "AO-102",
    { rank: 1 },
    [{ rank: 1 }, { rank: 1 }],
    [{ rank: 1 }, { place: 2 }],
    [{ rank: 1.5 }],
    [{ rank: "1" }],
    [1, 2],
    [{ rank: 1 }, null],
    [[{ rank: 1 }]],
  ])
    assert.equal(ui.inRecordedRank(value), null, JSON.stringify(value));
});

test("the saved result shows a ranked list in its recorded rank order and other values as they are", () => {
  const fields = {
    report_date: "2026-03-03",
    top_movers: recorded,
    totals: { b: 1, a: 2 },
  };
  assert.deepEqual(
    ui.savedFields({ status: "completed", result: { fields } }),
    [
      { name: "report_date", value: "2026-03-03" },
      {
        name: "top_movers",
        value: JSON.stringify(ui.inRecordedRank(recorded)),
      },
      { name: "totals", value: '{"b":1,"a":2}' },
    ],
  );
});
