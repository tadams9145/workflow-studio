import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  entryPoints: [new URL("../src/case-path.ts", import.meta.url).pathname],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const { casePath, connectionKey } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

// The pricing review's connections, and the steps the server records for a case run.
const edges = [
  { source: "opa", target: "opa-in-flight", port: "yes" },
  { source: "opa", target: "assess", port: "no" },
  { source: "opa-in-flight", target: "assess", port: "next" },
  { source: "assess", target: "summary", port: "next" },
  { source: "summary", target: "review", port: "next" },
  { source: "review", target: "publish", port: "approved" },
];
const ran = (...ids) =>
  ids.flatMap((node_id) =>
    node_id === "review"
      ? [{ node_id, status: "completed" }]
      : [
          { node_id, status: "started" },
          { node_id, status: "completed" },
        ],
  );
const keys = (...pairs) =>
  pairs.map(([source, port, target]) =>
    connectionKey({ source, port, target }),
  );

test("an approved case reaches every block on its branch and takes each connection once", () => {
  const path = casePath(
    "above-reference",
    ran("opa", "assess", "summary", "review", "publish"),
    edges,
  );
  assert.equal(path.name, "above-reference");
  assert.deepEqual(path.order, [
    "opa",
    "assess",
    "summary",
    "review",
    "publish",
  ]);
  assert.deepEqual(
    path.taken,
    keys(
      ["opa", "no", "assess"],
      ["assess", "next", "summary"],
      ["summary", "next", "review"],
      ["review", "approved", "publish"],
    ),
  );
  assert.equal(path.ended, "publish");
});

test("the branch a case took is the one drawn, not the one that rejoins beside it", () => {
  const path = casePath(
    "in-flight-opa",
    ran("opa", "opa-in-flight", "assess", "summary", "review"),
    edges,
  );
  assert.deepEqual(path.order, [
    "opa",
    "opa-in-flight",
    "assess",
    "summary",
    "review",
  ]);
  assert.ok(path.taken.includes(keys(["opa", "yes", "opa-in-flight"])[0]));
  assert.ok(path.taken.includes(keys(["opa-in-flight", "next", "assess"])[0]));
  assert.ok(!path.taken.includes(keys(["opa", "no", "assess"])[0]));
  assert.ok(!path.taken.includes(keys(["review", "approved", "publish"])[0]));
  assert.equal(path.ended, "review");
});

test("a case with no recorded steps has no path", () => {
  const path = casePath("empty", [], edges);
  assert.deepEqual(path.order, []);
  assert.deepEqual(path.taken, []);
  assert.equal(path.ended, null);
});

test("a step recorded for a block that is no longer connected takes no connection", () => {
  const path = casePath("odd", ran("opa", "publish"), edges);
  assert.deepEqual(path.order, ["opa", "publish"]);
  assert.deepEqual(path.taken, []);
});
