import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { canonicalJson, parseWireJson, sha256 } from "./dist/canonical.js";
import { certifiedType } from "./dist/release-contract.js";
import { guidelineOutputFields, parseWorkflowBundle } from "./dist/index.js";

const parity = JSON.parse(
  readFileSync(
    new URL(
      "../../studio_tests/fixtures/certified_types_parity.json",
      import.meta.url,
    ),
  ),
);
const ordinaryBundle = parity.rows
  .find((row) => row.name === "tickets/bundle/without-summary")
  .text.map((item) =>
    typeof item === "string" ? item : parity.parts[item.part],
  )
  .join("");
const operation = {
  kind: "per_line",
  trigger: "check",
  context: "pricing_line",
};

async function perLineBundle(editTable = () => {}) {
  const bundle = parseWireJson(ordinaryBundle);
  const { workflow, certified_type: type } = bundle.content;
  const role = type.roles.find((role) => role.kind === "logic");
  role.guideline_operation = operation;
  for (const graph of [workflow, ...type.variants]) {
    const rule = graph.nodes.find((node) => node.id === role.node);
    const frozen = graph.logic_definitions[rule.logic.digest];
    delete graph.logic_definitions[rule.logic.digest];
    frozen.definition.references = {
      pricing_guidelines: {
        version: 1,
        key: "rule_id",
        fields: [{ name: "rule_id", type: "string" }],
        rows: [{ rule_id: "synthetic" }],
      },
    };
    editTable(frozen.definition);
    frozen.digest = await sha256(frozen.definition);
    graph.logic_definitions[frozen.digest] = frozen;
    rule.logic.digest = frozen.digest;
    rule.guideline_operation = { ...operation };
    rule.bindings = {};
    const sources = {
      queue: "severity",
      reason: "contract_tier",
      remaining_minutes: "age_minutes",
    };
    for (const node of graph.nodes) {
      for (const [name, binding] of Object.entries(node.bindings)) {
        if (binding.source === rule.id)
          Object.assign(binding, { source: "input", field: sources[name] });
      }
    }
  }
  workflow.certified_type.digest = await sha256(type);
  return bundle;
}

async function parse(bundle) {
  bundle.digest = await sha256(bundle.content);
  return parseWorkflowBundle(canonicalJson(bundle));
}

test("a portable bundle retains the typed check and its exact rule and type pins", async () => {
  const bundle = await perLineBundle();
  const { workflow, certified_type: type } = bundle.content;
  assert.deepEqual((await certifiedType(type)).pin, workflow.certified_type);
  assert.equal(
    canonicalJson((await parse(bundle)).content),
    canonicalJson(bundle.content),
  );
});

test("review and save can bind the fixed pricing outputs in a portable bundle", async () => {
  const outputs = guidelineOutputFields();
  assert.ok(
    outputs.every(
      (field) => field.required && field.type === "string" && !field.nullable,
    ),
  );
  assert.deepEqual(
    Object.fromEntries(outputs.map((field) => [field.name, field.enum])),
    {
      route: ["standard-review", "senior-review", "return-to-preparer"],
      outcome: [
        "eligible",
        "additional_review",
        "open_change",
        "insufficient",
        "outside_scope",
      ],
      approval_level: ["standard", "senior"],
    },
  );
  const bundle = await perLineBundle();
  const { workflow, certified_type: type } = bundle.content;
  for (const graph of [workflow, ...type.variants]) {
    const rule = graph.nodes.find((node) => node.kind === "logic");
    for (const node of graph.nodes) {
      if (node.kind === "operation") {
        node.bindings.queue = { source: rule.id, field: "route", path: [] };
      }
      if (node.kind === "review" || node.kind === "publish") {
        node.bindings = Object.fromEntries(
          ["route", "outcome", "approval_level"].map((field) => [
            field,
            { source: rule.id, field, path: [] },
          ]),
        );
      }
    }
  }
  workflow.certified_type.digest = await sha256(type);
  await parse(bundle);
  for (const node of workflow.nodes.filter((node) => node.bindings.route)) {
    node.bindings.route.field = "queue";
  }
  await assert.rejects(parse(bundle), /Invalid Studio workflow bundle/);
});

test("a typed check cannot choose a callable or a different context", async () => {
  for (const edit of [
    (node) => delete node.guideline_operation.trigger,
    (node) => (node.guideline_operation.context = "input"),
    (node) => (node.guideline_operation.hook = "evaluate"),
    (node) =>
      (node.bindings.rule_id = {
        source: "input",
        field: "severity",
        path: [],
      }),
  ]) {
    const bundle = await perLineBundle();
    edit(bundle.content.workflow.nodes.find((node) => node.kind === "logic"));
    await assert.rejects(parse(bundle), /Invalid Studio workflow bundle/);
  }
});

test("only the declared role and supported table get the per-line input contract", async () => {
  const undeclared = await perLineBundle();
  delete undeclared.content.certified_type.roles.find(
    (role) => role.kind === "logic",
  ).guideline_operation;
  undeclared.content.workflow.certified_type.digest = await sha256(
    undeclared.content.certified_type,
  );
  await assert.rejects(parse(undeclared), /Invalid Studio workflow bundle/);
  const unpinned = await perLineBundle();
  delete unpinned.content.certified_type;
  delete unpinned.content.workflow.certified_type;
  await assert.rejects(parse(unpinned), /Invalid Studio workflow bundle/);
  for (const edit of [
    (definition) => delete definition.references,
    (definition) => (definition.references.pricing_guidelines.version = 2),
    (definition) => (definition.evaluator = "workflow-studio.eval/2"),
  ])
    await assert.rejects(
      parse(await perLineBundle(edit)),
      /Invalid Studio workflow bundle/,
    );

  const ordinary = parseWireJson(ordinaryBundle);
  ordinary.content.workflow.nodes.find(
    (node) => node.kind === "logic",
  ).bindings = {};
  await assert.rejects(parse(ordinary), /Invalid Studio workflow bundle/);
});
