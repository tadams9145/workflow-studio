import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/common/draft-recovery";
      export { sessionCaseEditStore } from "./src/common/case-recovery";
      export { HeldWork, holdCaseEdits, releaseCaseEdits, sessionRequestStore } from "./src/held-work";
      export { parseWireJson } from "../packages/workflow-studio-client/src/canonical";
      export { authoringWire } from "./src/workflow-authoring";
    `,
    resolveDir: new URL("..", import.meta.url).pathname,
    loader: "ts",
  },
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const api = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);
function storage() {
  const items = new Map();
  return {
    items,
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => items.set(key, value),
    removeItem: (key) => items.delete(key),
  };
}

const saved = {
  revision: 7,
  saved_at: "2026-12-11T10:00:00Z",
  spec: {
    id: "service-brief",
    name: "Service brief",
    nodes: [],
    edges: [],
    inputs: [],
    example_input: {},
    description: "Never copied when unchanged",
    logic_definitions: [{ id: "old" }],
  },
};

test("only the tab's changed draft fields and staged inputs are retained, with exact wire numbers", () => {
  const tab = storage();
  const next = {
    ...saved,
    spec: {
      ...saved.spec,
      name: "Edited",
      example_input: api.parseWireJson('{"amount":1.0}'),
    },
  };
  delete next.spec.logic_definitions;
  const inputs = { fields: [], example: '{"amount":2.0}', schema: null };
  api.keepDraftEdits(
    "lab:author",
    api.draftEdits(next, [saved], true, inputs),
    tab,
  );
  const [stored] = tab.items.values();
  assert.doesNotMatch(stored, /Never copied when unchanged/);
  const recovery = api.readDraftEdits("lab:author", tab);
  assert.deepEqual(recovery.inputs, inputs);
  assert.deepEqual(api.restoreDraftEdits(recovery, [saved]), next);
  assert.match(
    api.authoringWire(api.restoreDraftEdits(recovery, [saved]).spec),
    /"amount":1\.0/,
  );
  assert.equal(
    api.restoreDraftEdits(recovery, [{ ...saved, revision: 8 }]),
    null,
  );
});

test("staged inputs alone do not copy the draft and an identity change removes the tab copy", () => {
  const tab = storage();
  const inputs = {
    fields: [],
    example: '{"synthetic":"edited"}',
    schema: null,
  };
  api.keepDraftEdits(
    "lab:author",
    api.draftEdits(saved, [saved], false, inputs),
    tab,
  );
  assert.doesNotMatch(
    [...tab.items.values()][0],
    /Never copied when unchanged/,
  );
  assert.equal(api.readDraftEdits("lab:reviewer", tab), null);
  assert.equal(tab.items.size, 0);
});

test("a local draft can be restored again until its ID is taken by a saved workflow", () => {
  const local = { ...saved, revision: 0, saved_at: "" };
  const first = api.draftEdits(local, [], true, null);
  const restored = api.restoreDraftEdits(first, []);
  assert.deepEqual(restored, local);
  assert.deepEqual(
    api.restoreDraftEdits(api.draftEdits(restored, [local], true, null), []),
    local,
  );
  assert.equal(api.restoreDraftEdits(first, [saved]), null);
});

test("a verified identity clears other identities' request content and names this one's held workflows", () => {
  const tab = storage();
  const work = new api.HeldWork(api.sessionRequestStore(tab));
  work.confirmIdentity("lab:author");
  work.slot("lab:author", "request:ticket-desk").hold({
    state: "unknown",
    key: "synthetic-key",
    values: {},
    intent: {},
  });
  work.slot("lab:author", "cases:service-brief").hold({ cases: [] });
  assert.deepEqual(work.blockingWorkflows().sort(), [
    "service-brief",
    "ticket-desk",
  ]);
  work.confirmIdentity("lab:reviewer");
  assert.equal(tab.items.size, 0);
  assert.deepEqual(work.blockingWorkflows(), []);
});

test("unrun cases survive a reload for the same revision, with fresh edit generations", () => {
  const tab = storage();
  const owner = "lab:author";
  const first = new api.HeldWork(undefined, api.sessionCaseEditStore(tab));
  first.confirmIdentity(owner);
  const original = first.slot(owner, "cases:service-brief");
  const cases = [
    { name: "Synthetic case", values: api.parseWireJson('{"price":1.0}') },
  ];
  api.holdCaseEdits(original, 7, cases);
  const oldGeneration = original.get().generation;

  const reloaded = new api.HeldWork(undefined, api.sessionCaseEditStore(tab));
  reloaded.confirmIdentity(owner);
  assert.equal(
    reloaded.confirmCaseDrafts(new Map([["service-brief", 7]])),
    false,
  );
  assert.equal(reloaded.holding().edits, true);
  assert.deepEqual(reloaded.blockingWorkflows(), ["service-brief"]);
  const restored = reloaded.slot(owner, "cases:service-brief");
  assert.deepEqual(restored.get().cases, cases);
  assert.equal(api.releaseCaseEdits(restored, oldGeneration, 7), false);
  assert.equal(
    api.releaseCaseEdits(restored, restored.get().generation, 7),
    true,
  );
  assert.equal(tab.items.size, 0);
});

test("unrun cases are dropped when the draft revision or identity changes", () => {
  const tab = storage();
  const owner = "lab:author";
  const create = () =>
    new api.HeldWork(undefined, api.sessionCaseEditStore(tab));
  const original = create();
  original.confirmIdentity(owner);
  api.holdCaseEdits(original.slot(owner, "cases:changed"), 7, [
    { name: "Changed case" },
  ]);
  api.holdCaseEdits(original.slot(owner, "cases:unchanged"), 8, [
    { name: "Private edit" },
  ]);

  const reloaded = create();
  reloaded.confirmIdentity(owner);
  assert.equal(
    reloaded.confirmCaseDrafts(
      new Map([
        ["changed", 8],
        ["unchanged", 8],
      ]),
    ),
    true,
  );
  assert.equal(reloaded.slot(owner, "cases:changed").get(), undefined);
  assert.deepEqual(reloaded.blockingWorkflows(), ["unchanged"]);
  reloaded.confirmIdentity("lab:reviewer");
  assert.equal(
    reloaded.slot("lab:reviewer", "cases:unchanged").get(),
    undefined,
  );
  assert.equal(tab.items.size, 0);
});
