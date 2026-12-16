import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  entryPoints: [new URL("../src/version-changes.ts", import.meta.url).pathname],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const { changesHeadline, versionChanges } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

const active = {
  name: "Pricing change review",
  description: "Synthetic.",
  reads: ["The request", "The price agreement"],
  ai_drafts: ["A summary of the request, for the reviewer only"],
  rules: ["Finance rules choose a route"],
  decides: ["A reviewer approves or returns the proposal"],
  saves: ["The approved proposal"],
  access: ["Reads the request"],
  blocks: [
    { label: "Draft a request summary", kind: "operation", settings: [] },
    {
      label: "Review the exact proposal",
      kind: "review",
      settings: ["The reviewer has 60 minutes to decide"],
    },
  ],
  connections: [
    "Evaluate cited changes then Draft a request summary",
    "Draft a request summary then Review the exact proposal",
  ],
  digest: "a".repeat(64),
};

test("two versions with the same summary compare as no change", () => {
  const changes = versionChanges(active, structuredClone(active));
  assert.equal(changes.same, true);
  assert.deepEqual(changes.sections, []);
  assert.equal(
    changesHeadline(changes),
    "No change to what the workflow does.",
  );
});

test("a version without the AI draft lists what was removed and what was added, by section", () => {
  const next = {
    ...active,
    ai_drafts: [],
    blocks: [
      {
        label: "Review the exact proposal",
        kind: "review",
        settings: ["The reviewer has 30 minutes to decide"],
      },
    ],
    connections: ["Evaluate cited changes then Review the exact proposal"],
    digest: "b".repeat(64),
  };
  const changes = versionChanges(next, active);
  assert.equal(changes.same, false);
  assert.deepEqual(
    changes.sections.map((item) => item.title),
    ["What AI drafts", "How the blocks connect", "Blocks and their settings"],
  );
  const by = Object.fromEntries(
    changes.sections.map((item) => [item.title, item]),
  );
  assert.deepEqual(by["What AI drafts"], {
    title: "What AI drafts",
    added: [],
    removed: ["A summary of the request, for the reviewer only"],
  });
  assert.deepEqual(by["How the blocks connect"].added, [
    "Evaluate cited changes then Review the exact proposal",
  ]);
  assert.equal(by["How the blocks connect"].removed.length, 2);
  assert.deepEqual(by["Blocks and their settings"], {
    title: "Blocks and their settings",
    added: ["Review the exact proposal: The reviewer has 30 minutes to decide"],
    removed: [
      "Draft a request summary (operation)",
      "Review the exact proposal: The reviewer has 60 minutes to decide",
    ],
  });
  assert.equal(changes.added, 2);
  assert.equal(changes.removed, 5);
  assert.equal(
    changesHeadline(changes),
    "What the workflow does has changed: 2 lines added and 5 lines removed.",
  );
});

test("a renamed workflow is a change to its name and nothing else", () => {
  const changes = versionChanges(
    { ...active, name: "Pricing review", digest: "c".repeat(64) },
    active,
  );
  assert.deepEqual(changes.sections, [
    {
      title: "Name and description",
      added: ["Pricing review"],
      removed: ["Pricing change review"],
    },
  ]);
  assert.equal(
    changesHeadline(changes),
    "What the workflow does has changed: 1 line added and 1 line removed.",
  );
});

test("only the server's digest makes two summaries the same", () => {
  const changes = versionChanges(
    { ...structuredClone(active), digest: "d".repeat(64) },
    active,
  );
  assert.equal(changes.same, false);
  assert.deepEqual(changes.sections, []);
  assert.match(changesHeadline(changes), /Read both summaries before deciding/);
});
