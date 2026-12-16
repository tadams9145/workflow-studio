import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const base = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  absWorkingDir: base,
  stdin: {
    resolveDir: base,
    loader: "tsx",
    contents: `
      import { renderToStaticMarkup } from "react-dom/server";
      import { LogicExamplesEditor } from "./src/LogicExamples";
      import { LogicProgramEditor } from "./src/LogicProgram";
      import { LogicAssistance } from "./src/LogicAssistance";
      import { supportLogic } from "./src/support-logic";
      export { supportLogic, divisionLogic } from "./src/support-logic";
      export * from "./src/custom-logic";
      export * from "./src/integration-project";
      export * from "./src/frozen-logic-comparison";
      export { canonicalJson, sha256 } from "../packages/workflow-studio-client/src/canonical";
      export { validateLogicDefinition } from "../packages/workflow-studio-client/src/logic-contract";
      const noop = () => {};
      export function editors() {
        const definition = supportLogic();
        return [
          renderToStaticMarkup(<LogicProgramEditor api={noop} definition={definition} onChange={noop} onDenied={noop} />),
          renderToStaticMarkup(<LogicExamplesEditor definition={definition} savedCases={[]} onChange={noop} reasons={{}} onReasons={noop} />),
          renderToStaticMarkup(<LogicAssistance api={noop} definition={definition} onAdopt={noop} onDenied={noop} />),
        ];
      }
    `,
  },
  tsconfig: "tsconfig.json",
  jsx: "automatic",
  bundle: true,
  platform: "node",
  format: "cjs",
  write: false,
});
const mod = { exports: {} };
const { createRequire } = await import("node:module");
new Function("module", "exports", "require", bundle.text)(
  mod,
  mod.exports,
  createRequire(import.meta.url),
);
const logic = mod.exports;

test("support and division examples satisfy the repository TypeScript data contract", () => {
  for (const rule of [logic.supportLogic(), logic.divisionLogic()]) {
    assert.equal(logic.validateLogicDefinition(rule), rule);
  }
  const support = logic.supportLogic();
  assert.deepEqual(
    support.cases.find((item) => item.id === "age-fifty").expect.outputs,
    {
      remaining_minutes: 10,
      queue: "standard",
      reason: "within_target",
    },
  );
  assert.equal(
    support.cases.find((item) => item.id === "absent-tier").expect.code,
    "missing_required",
  );
});

test("proposal diff exposes final and Otherwise changes plus every removed row formula", () => {
  const before = logic.supportLogic();
  const after = structuredClone(before);
  const [removed] = after.table.rows.splice(0, 1);
  after.outputs.remaining_minutes = {
    id: "new-output",
    op: "literal",
    type: "integer",
    value: 45,
  };
  after.table.otherwise.queue.value = "urgent";
  const changes = logic.changedFormulas(before, after);
  assert.deepEqual(
    changes.find(({ slot }) => slot === "Final output remaining_minutes"),
    {
      slot: "Final output remaining_minutes",
      before: 'ref("remaining_minutes")',
      after: "45",
    },
  );
  assert.deepEqual(
    changes.find(({ slot }) => slot === "Otherwise output queue"),
    {
      slot: "Otherwise output queue",
      before: '"manual_review"',
      after: '"urgent"',
    },
  );
  assert.equal(
    changes.filter(
      ({ slot, after }) =>
        slot.startsWith(`Row ${removed.id} `) && after === undefined,
    ).length,
    3,
  );
  assert.deepEqual(logic.changedFormulas(before, structuredClone(before)), []);
});

test("moving a constant clones unique clause IDs; converting divergent table output preserves all rows", () => {
  const original = logic.supportLogic();
  const field = "remaining_minutes";
  const output = original.output_fields.find(({ name }) => name === field);
  const common = { id: "constant", op: "literal", type: "integer", value: 7 };
  original.outputs[field] = common;
  const moved = logic.moveOutputToTable(original, output);
  assert.equal(Object.hasOwn(moved.outputs, field), false);
  const all = [
    moved.table.otherwise[field],
    ...moved.table.rows.map((row) => row.outputs[field]),
  ];
  assert.equal(new Set(all.map((expr) => expr.id)).size, all.length);
  assert.ok(
    all.every(
      (expr) => logic.expressionSource(expr) === logic.expressionSource(common),
    ),
  );
  assert.deepEqual(logic.moveOutputToCommon(moved, output, common), original);
  assert.equal(
    logic.moveOutputToCommon(
      original,
      original.output_fields.find(({ name }) => name === "queue"),
      common,
    ),
    original,
  );
  assert.equal(original.table.rows[0].outputs.queue.value, "needs_information");
});

test("moving a calculation cannot rename expected divide-by-zero clauses", () => {
  const definition = logic.divisionLogic();
  const field = definition.output_fields[0];
  definition.table = { rows: [], otherwise: {} };
  assert.equal(logic.moveOutputToTable(definition, field), definition);
  const calculation = definition.outputs.quotient;
  definition.outputs = {};
  definition.table.otherwise.quotient = calculation;
  definition.table.rows = [
    {
      id: "row",
      when: { id: "when", op: "literal", type: "boolean", value: true },
      outputs: { quotient: { ...calculation, id: "row-divide" } },
    },
  ];
  assert.equal(
    logic.moveOutputToCommon(definition, field, calculation),
    definition,
  );
  assert.equal(
    definition.cases.find((item) => item.id === "zero").expect.clause_id,
    "quotient",
  );
});

test("focus moves to the next entry, then the previous entry, then Add", () => {
  const previous = { focus: () => calls.push("previous") };
  const next = { focus: () => calls.push("next") };
  const add = { focus: () => calls.push("add") };
  const calls = [];
  const entry = (target) => ({
    matches: () => true,
    querySelector: () => target,
  });
  const row = {
    previousElementSibling: entry(previous),
    nextElementSibling: entry(next),
  };
  const old = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = (action) => action();
  try {
    const button = { closest: () => row };
    logic.focusAfterRemoval(button, "[data-row]", add);
    row.nextElementSibling = null;
    logic.focusAfterRemoval(button, "[data-row]", add);
    row.previousElementSibling = null;
    logic.focusAfterRemoval(button, "[data-row]", add);
  } finally {
    if (old) globalThis.requestAnimationFrame = old;
    else delete globalThis.requestAnimationFrame;
  }
  assert.deepEqual(calls, ["next", "previous", "add"]);
});

test("typed authoring exposes labeled native inputs and editable rule formulas", () => {
  const [program, examples, assistance] = logic.editors();
  assert.match(program, /Edit Derived formula for remaining_minutes/);
  assert.match(program, /Edit Otherwise output queue/);
  assert.match(program, /Common output formula/);
  assert.match(examples, /Expected outcome/);
  assert.match(examples, /contract_tier presence/);
  assert.match(examples, /Null \(invalid for this field\)/);
  assert.match(assistance, /Preview proposal/);
  assert.match(assistance, /Map the remaining columns/);
});

test("access errors invalidate protected previews while optimistic conflicts remain recoverable", async () => {
  for (const statusCode of [401, 403, 404])
    assert.equal(logic.logicAccessDenied({ statusCode }), true);
  for (const statusCode of [409, 422, 500, undefined])
    assert.equal(logic.logicAccessDenied({ statusCode }), false);
  const author = await readFile(
    new URL("../src/CustomLogic.tsx", import.meta.url),
    "utf8",
  );
  assert.match(author, /setAccessLost\(true\)/);
  for (const reset of [
    "Catalog",
    "Usage",
    "Versions",
    "Batch",
    "Trial",
    "Comparison",
  ])
    assert.match(author, new RegExp(`set${reset}\\((null|\\[\\])\\)`));
  const assistant = await readFile(
    new URL("../src/LogicAssistance.tsx", import.meta.url),
    "utf8",
  );
  assert.match(assistant, /logicAccessDenied\(reason\)/);
  assert.match(assistant, /onDenied\(\)/);
});

test("switching an edited text formula to the builder parses before changing the view", async () => {
  const source = await readFile(
    new URL("../src/LogicFormula.tsx", import.meta.url),
    "utf8",
  );
  assert.match(
    source,
    /mode === "text" && !text\.parsed\) void apply\(false\)/,
  );
  const parse = source.indexOf("await api<{ expr: LogicExpression }>");
  const builder = source.indexOf('setMode("builder");', parse);
  const preserve = source.indexOf("setText({ ...text, parsed: true })", parse);
  assert.ok(parse >= 0 && preserve > parse && preserve < builder);
  assert.match(source.slice(parse, preserve), /"\/logic\/parse"/);
});

async function integrationFixture(withLogic) {
  const definition = logic.divisionLogic();
  const logicDigest = await logic.sha256(definition);
  const spec = {
    schema_version: withLogic ? 4 : 1,
    id: "published-ticket",
    name: "Published ticket",
    description: "",
    inputs: [
      {
        name: "value",
        required: true,
        type: "integer",
        nullable: false,
        enum: [],
        format: null,
        properties: [],
        items: null,
        max_items: 50,
      },
    ],
    example_input: { value: 2 },
    nodes: [
      {
        id: "save",
        kind: "publish",
        label: "Save",
        operation: null,
        bindings: { value: { source: "input", field: "value", path: [] } },
        equals: null,
        position: { x: 0, y: 0 },
      },
    ],
    edges: [],
  };
  if (withLogic) {
    spec.inputs = definition.inputs.map((field) => ({
      required: true,
      nullable: false,
      enum: [],
      properties: [],
      items: null,
      max_items: 50,
      ...field,
    }));
    spec.example_input = definition.cases[0].inputs;
    spec.logic_definitions = {
      [logicDigest]: {
        id: definition.id,
        version: 1,
        digest: logicDigest,
        definition,
      },
    };
    spec.nodes.unshift({
      id: "calculate",
      kind: "logic",
      label: "Calculate",
      operation: null,
      equals: null,
      position: { x: 0, y: 0 },
      logic: { id: definition.id, version: 1, digest: logicDigest },
      bindings: Object.fromEntries(
        definition.inputs.map(({ name }) => [
          name,
          { source: "input", field: name, path: [] },
        ]),
      ),
    });
    spec.nodes[1].bindings = {
      quotient: { source: "calculate", field: "quotient", path: [] },
    };
    spec.edges.push({ source: "calculate", target: "save", port: "next" });
  }
  const floatWire = (value) =>
    logic
      .canonicalJson(value)
      .replaceAll('"position":{"x":0,"y":0}', '"position":{"x":0.0,"y":0.0}');
  const material = { spec, operations: {}, team: "lab" };
  const release = {
    id: "rel_000000000000000000000000",
    workflow_id: spec.id,
    version: 1,
    digest: createHash("sha256").update(floatWire(material)).digest("hex"),
    created_at: "2026-11-17T12:00:00Z",
  };
  const schema_version = withLogic ? 2 : 1;
  const manifest = {
    schema_version,
    workflow_id: release.workflow_id,
    release_id: release.id,
    release_digest: release.digest,
    release_version: 1,
    generator_version: "0.10.0",
    operation_digests: {},
    ...(withLogic
      ? {
          logic_digests: {
            [logicDigest]: {
              id: definition.id,
              version: 1,
              language: definition.language,
              evaluator: definition.evaluator,
              profile: definition.profile,
            },
          },
        }
      : {}),
  };
  return {
    release,
    project: {
      manifest,
      files: {
        "release-contract.json": floatWire({
          schema_version,
          release: { ...release, material },
        }),
        "consumer-lock.json": logic.canonicalJson(manifest),
        "worker.py": "print('generated')",
      },
    },
  };
}

test("Workbench admits verified v1 and v2 generated files and rejects substituted locks", async () => {
  for (const withLogic of [false, true]) {
    const { release, project } = await integrationFixture(withLogic);
    assert.equal(
      (await logic.verifyIntegrationProject(project, release))["worker.py"],
      "print('generated')",
    );
    const altered = structuredClone(project);
    altered.manifest.schema_version = withLogic ? 1 : 2;
    await assert.rejects(() =>
      logic.verifyIntegrationProject(altered, release),
    );
    const corrupted = structuredClone(project);
    corrupted.files["consumer-lock.json"] = logic.canonicalJson({
      ...project.manifest,
      generator_version: "0.11.0",
    });
    await assert.rejects(() =>
      logic.verifyIntegrationProject(corrupted, release),
    );
  }
});

test("frozen adoption compares removed older cases and retains original digests and expectations", async () => {
  const v1 = logic.supportLogic();
  const v2 = structuredClone(v1);
  v2.derived[0].expr.args[0].value = 45;
  v2.cases = v2.cases.filter((item) => item.id !== "age-fifty");
  const freeze = async (definition, version) => ({
    id: definition.id,
    version,
    digest: await logic.sha256(definition),
    definition,
  });
  const baseline = await freeze(v1, 1);
  const candidate = await freeze(v2, 2);
  const requests = [];
  const mock = async (path, method, body) => {
    assert.equal(path, "/logic/assistance/compare");
    assert.equal(method, "POST");
    const { definition, digest, cases } = JSON.parse(body);
    requests.push({ definition, digest, cases });
    const target = definition.derived[0].expr.args[0].value;
    return {
      digest,
      cases_digest: await logic.sha256(cases),
      batch: {
        cases: cases.map((sample) => {
          const remaining = target - sample.inputs.age_minutes;
          return {
            id: sample.id,
            actual: {
              kind: "output",
              outputs: {
                remaining_minutes: remaining,
                queue: remaining > 0 ? "standard" : "urgent",
              },
            },
          };
        }),
      },
    };
  };
  const result = await logic.compareFrozenExamples(mock, baseline, candidate);
  assert.equal(result.baseline.digest, baseline.digest);
  assert.equal(result.candidate.digest, candidate.digest);
  assert.equal(result.casesDigest, await logic.sha256(v1.cases));
  assert.equal(requests.length, 2);
  assert.deepEqual(
    requests.map(({ cases }) => cases),
    [v1.cases, v1.cases],
  );
  assert.deepEqual(
    requests.map(({ definition }) => definition),
    [v1, v2],
  );
  const retained = result.results.find(
    ({ sample }) => sample.id === "age-fifty",
  );
  assert.equal(retained.sample.expect.outputs.remaining_minutes, 10);
  assert.deepEqual(retained.before.outputs, {
    remaining_minutes: 10,
    queue: "standard",
  });
  assert.deepEqual(retained.after.outputs, {
    remaining_minutes: -5,
    queue: "urgent",
  });
  assert.equal(
    candidate.definition.cases.some((item) => item.id === "age-fifty"),
    false,
  );
  await assert.rejects(() =>
    logic.compareFrozenExamples(mock, baseline, {
      ...candidate,
      digest: "0".repeat(64),
    }),
  );
  assert.equal(requests.length, 2);
});

test("frozen comparison sends a near-limit frozen definition unchanged and rejects unmatched echoed digests", async () => {
  const first = logic.divisionLogic();
  const second = structuredClone(first);
  const filler = (id, length) => ({
    id,
    inputs: { padding: "x".repeat(length) },
    expect: { kind: "input_error", code: "invalid_input" },
  });
  first.cases.push(filler("older-long-input", 10000));
  second.cases.push(
    ...Array.from({ length: 16 }, (_, index) =>
      filler(`large-${index}`, 15000),
    ),
  );
  second.cases.push(filler("large-final", 15000));
  second.cases.push(filler("max-tail", 0));
  const limit = 256 * 1024;
  second.cases.at(-1).inputs.padding = "x".repeat(
    limit - logic.canonicalJson(second).length,
  );
  assert.equal(logic.canonicalJson(second).length, limit);
  const freeze = async (definition, version) => ({
    id: definition.id,
    digest: await logic.sha256(definition),
    version,
    definition,
  });
  const baseline = await freeze(first, 1);
  const candidate = await freeze(second, 2);
  const respond = async (path, method, body) => {
    assert.equal(path, "/logic/assistance/compare");
    assert.equal(method, "POST");
    const { definition, digest, cases } = JSON.parse(body);
    assert.equal(await logic.sha256(definition), digest);
    assert.deepEqual(cases, first.cases);
    if (digest === candidate.digest) {
      assert.equal(logic.canonicalJson(definition).length, limit);
      assert.ok(body.length > limit);
      assert.deepEqual(definition, second);
    }
    return {
      digest,
      cases_digest: await logic.sha256(cases),
      batch: {
        cases: cases.map((sample) => ({
          id: sample.id,
          actual: sample.expect,
        })),
      },
    };
  };
  const comparison = await logic.compareFrozenExamples(
    respond,
    baseline,
    candidate,
  );
  assert.equal(comparison.results.length, first.cases.length);
  for (const field of ["digest", "cases_digest"]) {
    await assert.rejects(
      () =>
        logic.compareFrozenExamples(
          async (...args) => ({
            ...(await respond(...args)),
            [field]: "0".repeat(64),
          }),
          baseline,
          candidate,
        ),
      /did not match/,
    );
  }
});
