// The read-only picture of a typed draft: what is drawn, and the words that stand for it.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `export * from "./src/type-picture.ts";`,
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
const { typePicture } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const node = (id, kind, label, x, extra = {}) => ({
  id,
  kind,
  label,
  operation: null,
  bindings: {},
  equals: null,
  position: { x, y: 250 },
  ...extra,
});
const role = (name, nodeId, label, kind, more = {}) => ({
  role: name,
  node: nodeId,
  label,
  detail: `The ${label} block.`,
  kind,
  operation: null,
  logic_id: null,
  required: true,
  ai_draft: false,
  connect: "",
  draft_use: "",
  ...more,
});
const definition = {
  id: "ticket-review",
  label: "Ticket review",
  roles: [
    role("check", "check", "Urgency check", "condition"),
    role("lookup", "lookup", "Ticket lookup", "operation", {
      operation: "tickets.lookup.v1",
    }),
    role("summary", "summary", "AI summary", "operation", {
      operation: "model.summary.v1",
      ai_draft: true,
      required: false,
    }),
    role("review", "review", "Review", "review"),
    role("save", "save", "Save result", "publish"),
  ],
};
const spec = {
  nodes: [
    node("check", "condition", "Is it urgent?", 60),
    node("lookup", "operation", "Read the ticket", 350, {
      operation: "tickets.lookup.v1",
    }),
    node("summary", "operation", "Draft a summary", 640, {
      operation: "model.summary.v1",
    }),
    node("review", "review", "Decide", 930),
    node("save", "publish", "Save it", 1220),
  ],
  edges: [
    { source: "check", port: "yes", target: "lookup" },
    { source: "check", port: "no", target: "review" },
    { source: "lookup", port: "next", target: "summary" },
    { source: "summary", port: "next", target: "review" },
    { source: "review", port: "approved", target: "save" },
  ],
};
const none = new Map();

test("every block of the draft is drawn where the type placed it, named by its role", () => {
  const picture = typePicture(definition, spec, none, true);
  assert.deepEqual(
    picture.blocks.map((block) => [
      block.id,
      block.position.x,
      block.title,
      block.caption,
      block.icon,
      block.ports,
      block.accepted,
    ]),
    [
      [
        "check",
        60,
        "Is it urgent?",
        "Urgency check",
        "condition",
        ["yes", "no"],
        true,
      ],
      [
        "lookup",
        350,
        "Read the ticket",
        "Ticket lookup",
        "api",
        ["next"],
        true,
      ],
      [
        "summary",
        640,
        "Draft a summary",
        "AI summary (draft)",
        "model",
        ["next"],
        true,
      ],
      ["review", 930, "Decide", "Review", "review", ["approved"], true],
      ["save", 1220, "Save it", "Save result", "publish", [], true],
    ],
  );
  assert.deepEqual(
    picture.connections.map((edge) => [edge.source, edge.port, edge.target]),
    spec.edges.map((edge) => [edge.source, edge.port, edge.target]),
  );
});

test("a block still named after its role does not give that name twice", () => {
  const fresh = {
    nodes: [
      node("check", "condition", "Urgency check", 60),
      node("summary", "operation", "AI summary", 350, {
        operation: "model.summary.v1",
      }),
    ],
    edges: [],
  };
  assert.deepEqual(
    typePicture(definition, fresh, none, true).blocks.map((block) => [
      block.title,
      block.caption,
    ]),
    [
      ["Urgency check", "Required block"],
      ["AI summary", "Optional block"],
    ],
  );
});

test("the words for the picture name every block and connection, in the list's order", () => {
  const picture = typePicture(definition, spec, none, true);
  assert.equal(
    picture.words,
    "Diagram of 5 blocks and 5 connections. " +
      "Is it urgent? goes to Read the ticket when yes and to Decide when no. " +
      "Read the ticket goes to Draft a summary. " +
      "Draft a summary goes to Decide. " +
      "Decide goes to Save it on approval. " +
      "Save it ends the workflow.",
  );
  const empty = typePicture(definition, { nodes: [], edges: [] }, none, true);
  assert.equal(empty.words, "Diagram with no blocks yet.");
  const one = typePicture(
    definition,
    { nodes: [spec.nodes[0]], edges: [] },
    none,
    true,
  );
  assert.equal(
    one.words,
    "Diagram of 1 block and no connections. Is it urgent? is not connected to anything.",
  );
});

test("a block the server refused carries its problems, and nothing reads as accepted until checked", () => {
  const refused = new Map([
    ["review", [{ code: "x", message: "Connect it." }]],
  ]);
  const picture = typePicture(definition, spec, refused, true);
  const review = picture.blocks.find((block) => block.id === "review");
  assert.deepEqual(review.problems, ["Connect it."]);
  // One refused block means the draft as a whole was not accepted.
  assert.ok(picture.blocks.every((block) => !block.accepted));
  assert.match(picture.words, /Decide has 1 problem\./);
  const unchecked = typePicture(definition, spec, none, false);
  assert.ok(unchecked.blocks.every((block) => !block.accepted));
});

test("a block outside the type is drawn too, named by what it is", () => {
  const extra = {
    nodes: [...spec.nodes, node("stray", "operation", "Stray step", 1510)],
    edges: spec.edges,
  };
  const picture = typePicture(definition, extra, none, true);
  const stray = picture.blocks.at(-1);
  assert.deepEqual(
    [stray.id, stray.caption, stray.icon],
    ["stray", "Not part of this type", "api"],
  );
  assert.match(picture.words, /Stray step is not connected to anything\./);
});

test("blocks that share a place are set out in a row in the list's order", () => {
  const stacked = {
    nodes: spec.nodes.map((item) => ({ ...item, position: { x: 0, y: 0 } })),
    edges: spec.edges,
  };
  const xs = typePicture(definition, stacked, none, true).blocks.map(
    (block) => block.position.x,
  );
  assert.deepEqual(
    xs,
    [...xs].sort((a, b) => a - b),
  );
  assert.equal(new Set(xs).size, 5);
});
