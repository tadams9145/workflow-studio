import { canonicalJson, sha256, wireFloat } from "./canonical.js";
import {
  array,
  boundedText,
  checkPayload,
  checkValue,
  integer,
  invalidRelease,
  logicFieldList,
  matches,
  namePattern,
  object,
  requireValid,
  safeLogicField,
} from "./schema-wire.js";
import type { Data } from "./schema-wire.js";
import type {
  FieldSpec,
  LogicDefinition,
  LogicFrozen,
  LogicPin,
  ValueSchema,
} from "./types.js";
import { jsonData } from "./wire.js";

export const definitionBytes = 256 * 1024;
export const batchBytes = 1024 * 1024;
export const digestPattern = /^[a-f0-9]{64}$/;
export const evaluatorPattern = /^workflow-studio\.eval\/[1-9][0-9]{0,8}$/;

type Operator = { min: number; max?: number; attrs?: string };
const operators = new Map<string, Operator>([
  ...["add", "sub", "mul", "eq", "ne", "lt", "le", "gt", "ge", "coalesce"].map(
    (op) => [op, { min: 2 }] as const,
  ),
  ...[
    "missing",
    "is_null",
    "not",
    "length",
    "to_integer",
    "to_decimal",
    "sum",
  ].map((op) => [op, { min: 1 }] as const),
  ["if", { min: 3 }],
  ["div", { min: 2, attrs: "scale rounding" }],
  ["round", { min: 1, attrs: "scale rounding" }],
  ["and", { min: 2, max: 512 }],
  ["or", { min: 2, max: 512 }],
  ["in", { min: 2, max: 512 }],
  ["concat", { min: 1, max: 512 }],
  ["field", { min: 1, attrs: "field" }],
  ["set_field", { min: 2, attrs: "field" }],
  ["map", { min: 2, attrs: "field" }],
  ["filter", { min: 2, attrs: "field" }],
  ["group_sum", { min: 1, attrs: "field value_field" }],
  ["lookup", { min: 1, attrs: "table" }],
  ["missing_ids", { min: 2, attrs: "field" }],
]);

const literalSchemas = new Map<string, ValueSchema>([
  ["integer", { type: "integer" }],
  ["decimal", { type: "string", format: "decimal" }],
  ["date", { type: "string", format: "date" }],
  ["string", { type: "string" }],
  ["boolean", { type: "boolean" }],
]);

function identity(item: Data, seen: Set<string>): void {
  requireValid(matches(item.id, namePattern) && !seen.has(item.id));
  seen.add(item.id);
}

class Expressions {
  private readonly ids = new Set<string>();

  constructor(private readonly references: Set<string>) {}

  validate(value: unknown, names: Set<string>, depth = 1): void {
    requireValid(depth <= 16 && this.ids.size < 512);
    const expression = object(value);
    identity(expression, this.ids);
    const { op } = expression;
    if (op === "ref") {
      object(value, "id op name");
      requireValid(
        safeLogicField(expression.name) && names.has(expression.name),
      );
      return;
    }
    if (op === "literal") {
      object(value, "id op type value");
      if (expression.type === "null") requireValid(expression.value === null);
      else {
        const schema = literalSchemas.get(expression.type as string);
        requireValid(schema);
        checkValue(schema, expression.value, wireFloat(expression, "value"));
      }
      return;
    }
    const operator = operators.get(op as string);
    requireValid(operator);
    object(value, "id op args" + (operator.attrs ? " " + operator.attrs : ""));
    const args = array(
      expression.args,
      operator.max ?? operator.min,
      operator.min,
    );
    if (op === "div" || op === "round") {
      requireValid(integer(expression, "scale", expression.scale, 0, 6));
      requireValid(
        expression.rounding === "half_even" ||
          expression.rounding === "half_up",
      );
    }
    const { field, value_field: valueField, table } = expression;
    if (Object.hasOwn(expression, "field")) requireValid(safeLogicField(field));
    if (op === "group_sum")
      requireValid(safeLogicField(valueField) && field !== valueField);
    if (op === "lookup")
      requireValid(matches(table, namePattern) && this.references.has(table));
    if (op === "map" || op === "filter")
      requireValid(!names.has(field as string));
    for (const [index, argument] of args.entries()) {
      const scope =
        index === 1 && (op === "map" || op === "filter")
          ? new Set([...names, field as string])
          : names;
      this.validate(argument, scope, depth + 1);
    }
    if (op === "missing" || op === "is_null" || op === "coalesce")
      requireValid(object(args[0]).op === "ref");
    if (op === "in")
      requireValid(args.slice(1).every((arg) => object(arg).op === "literal"));
  }

  outputs(value: unknown, outputs: Set<string>, names: Set<string>): string[] {
    const mapping = object(value);
    for (const [key, expression] of Object.entries(mapping)) {
      requireValid(outputs.has(key));
      this.validate(expression, names);
    }
    return Object.keys(mapping);
  }
}

function validateReferences(value: unknown): Set<string> {
  const references = object(value);
  for (const [name, item] of Object.entries(references)) {
    const ref = object(item, "version rows key fields");
    requireValid(
      matches(name, namePattern) &&
        integer(ref, "version", ref.version, 1, Number.MAX_SAFE_INTEGER),
    );
    const key = ref.key;
    requireValid(safeLogicField(key));
    const fields = logicFieldList(ref.fields);
    const schema = fields.find((field) => field.name === key);
    requireValid(
      schema &&
        schema.required &&
        !schema.nullable &&
        schema.type !== "array" &&
        schema.type !== "object",
    );
    const keys = new Set<string>();
    for (const row of array(ref.rows, 50)) {
      const data = object(row);
      requireValid(Object.hasOwn(data, key));
      checkPayload(fields, data);
      const item = data[key];
      const identity =
        schema.format === "decimal" && typeof item === "string"
          ? item.replace(/0+$/, "").replace(/\.$/, "").replace(/^-0$/, "0")
          : canonicalJson(item, false);
      requireValid(!keys.has(identity));
      keys.add(identity);
    }
  }
  return new Set(Object.keys(references));
}

export function validateLogicCases(
  value: unknown,
  outputs?: FieldSpec[],
): void {
  jsonData(value, 0, 64);
  requireValid(canonicalJson(value).length <= batchBytes);
  const ids = new Set<string>();
  for (const item of array(value, 100)) {
    const entry = object(item, "id inputs expect");
    identity(entry, ids);
    requireValid(canonicalJson(object(entry.inputs)).length <= 16000);
    const expected = object(entry.expect);
    if (expected.kind === "output") {
      object(expected, "kind outputs");
      requireValid(canonicalJson(object(expected.outputs)).length <= 16000);
      if (outputs) checkPayload(outputs, expected.outputs);
    } else {
      object(expected, "kind code", "field clause_id");
      requireValid(
        expected.kind === "input_error" || expected.kind === "evaluation_error",
      );
      requireValid(matches(expected.code, namePattern));
      if (Object.hasOwn(expected, "field"))
        requireValid(safeLogicField(expected.field));
      if (Object.hasOwn(expected, "clause_id"))
        requireValid(matches(expected.clause_id, namePattern));
    }
  }
}

export function validateLogicDefinition(value: unknown): LogicDefinition {
  try {
    jsonData(value, 0, 64);
    requireValid(canonicalJson(value).length <= definitionBytes);
    const data = object(
      value,
      "id label description language evaluator profile inputs output_fields constraints derived table outputs cases",
      "references provenance",
    );
    requireValid(
      matches(data.id, namePattern) &&
        boundedText(data.label, 60, 1) &&
        boundedText(data.description, 300) &&
        data.language === "workflow-studio.logic/1" &&
        data.profile === "bounded/1" &&
        matches(data.evaluator, evaluatorPattern),
    );
    const inputs = new Map(
      logicFieldList(data.inputs).map((field) => [field.name, field]),
    );
    const fields = logicFieldList(data.output_fields);
    requireValid(fields.length);
    const outputs = new Set(fields.map((field) => field.name));
    for (const [name, item] of Object.entries(object(data.constraints))) {
      const constraint = object(item, "minimum");
      requireValid(
        inputs.get(name)?.type === "integer" &&
          integer(
            constraint,
            "minimum",
            constraint.minimum,
            -Number.MAX_SAFE_INTEGER,
            Number.MAX_SAFE_INTEGER,
          ),
      );
    }
    if (Object.hasOwn(data, "provenance")) {
      const provenance = object(data.provenance, "source source_digest");
      requireValid(
        typeof provenance.source === "string" &&
          matches(provenance.source_digest, digestPattern),
      );
    }
    const references = Object.hasOwn(data, "references")
      ? validateReferences(data.references)
      : new Set<string>();
    const names = new Set(inputs.keys());
    const expressions = new Expressions(references);
    const derivedIds = new Set<string>();
    for (const item of array(data.derived, 12)) {
      const derived = object(item, "id name expr");
      identity(derived, derivedIds);
      requireValid(safeLogicField(derived.name) && !names.has(derived.name));
      expressions.validate(derived.expr, names);
      names.add(derived.name);
    }
    for (const output of expressions.outputs(data.outputs, outputs, names))
      outputs.delete(output);
    if (data.table === null) requireValid(outputs.size === 0);
    else {
      const table = object(data.table, "rows otherwise");
      const rowIds = new Set<string>();
      const maps = [table.otherwise];
      for (const item of array(table.rows, 50)) {
        const row = object(item, "id when outputs");
        identity(row, rowIds);
        requireValid(row.id !== "otherwise");
        expressions.validate(row.when, names);
        maps.push(row.outputs);
      }
      for (const mapping of maps)
        requireValid(
          expressions.outputs(mapping, outputs, names).length === outputs.size,
        );
    }
    validateLogicCases(data.cases, fields);
    return value as LogicDefinition;
  } catch {
    throw invalidRelease("Invalid Studio logic definition.");
  }
}

function pin(value: unknown, frozen = false): LogicPin {
  const data = object(
    value,
    "id version digest" + (frozen ? " definition" : ""),
  );
  requireValid(
    matches(data.id, namePattern) &&
      matches(data.digest, digestPattern) &&
      integer(data, "version", data.version, 1, Number.MAX_SAFE_INTEGER),
  );
  return data as unknown as LogicPin;
}

export function logicPin(value: unknown): LogicPin {
  return pin(value);
}

export function prepareFrozenLogic(value: unknown): LogicFrozen {
  jsonData(value, 0, 64);
  const { id } = pin(value, true);
  const definition = validateLogicDefinition(object(value).definition);
  requireValid(definition.id === id);
  return value as LogicFrozen;
}

export async function validateFrozenLogic(
  value: unknown,
): Promise<LogicFrozen> {
  const frozen = prepareFrozenLogic(value);
  await verifyFrozenLogicDigest(frozen);
  return frozen;
}

export async function verifyFrozenLogicDigest(
  frozen: LogicFrozen,
): Promise<void> {
  if ((await sha256(frozen.definition)) !== frozen.digest)
    throw invalidRelease("Studio logic definition digest mismatch.");
}
