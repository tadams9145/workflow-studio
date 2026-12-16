import type {
  FieldSpec,
  JsonValue,
  LogicCaseIssue,
  LogicDraft,
  LogicExplanation as SharedLogicExplanation,
  LogicTestResult,
  LogicDefinition,
  LogicExpression,
  LogicFrozen,
  Workflow,
} from "./types";
import { checkPayload } from "../../packages/workflow-studio-client/src/schema-wire";
import { authoringWire } from "./workflow-authoring";

export type LogicApi = <T>(
  path: string,
  method?: string,
  body?: unknown,
  decode?: (source: string) => Promise<T>,
) => Promise<T>;

export type LogicRecord = LogicDraft;
export type LogicIssue = LogicCaseIssue;
export type LogicExplanation = SharedLogicExplanation;
export type LogicBatch = LogicTestResult;
export type Evaluation = LogicBatch["cases"][number]["actual"];

export function focusAfterRemoval(
  button: HTMLElement,
  itemSelector: string,
  fallback: HTMLElement | null,
) {
  const item = button.closest(itemSelector);
  const neighbor = (element: Element | null | undefined) =>
    element?.matches(itemSelector)
      ? element.querySelector<HTMLElement>("summary, input, button")
      : undefined;
  const target =
    neighbor(item?.nextElementSibling) ??
    neighbor(item?.previousElementSibling) ??
    fallback;
  requestAnimationFrame(() => target?.focus());
}

export function logicStatus(error: unknown) {
  return error && typeof error === "object" && "statusCode" in error
    ? error.statusCode
    : undefined;
}

export function logicAccessDenied(error: unknown) {
  return [401, 403, 404].includes(Number(logicStatus(error)));
}

export const logicPath = (id: string) =>
  `/logic/definitions/${encodeURIComponent(id)}`;

export const newLogicId = (prefix: string) =>
  `${prefix}-${crypto.randomUUID().slice(0, 8)}`;

export function emptyLogic(): LogicDefinition {
  return {
    id: "",
    label: "",
    description: "",
    language: "workflow-studio.logic/1",
    evaluator: "workflow-studio.eval/1",
    profile: "bounded/1",
    inputs: [],
    output_fields: [],
    constraints: {},
    derived: [],
    table: null,
    outputs: {},
    cases: [],
  };
}

export function expressionSource(expr: LogicExpression): string {
  if ("name" in expr) return `ref(${JSON.stringify(expr.name)})`;
  if ("value" in expr) {
    if (expr.type === "date" || expr.type === "decimal")
      return `${expr.type}(${JSON.stringify(expr.value)})`;
    return JSON.stringify(expr.value);
  }
  const operands = expr.args.map(expressionSource);
  if ("scale" in expr) operands.push(String(expr.scale));
  if ("rounding" in expr) operands.push(JSON.stringify(expr.rounding));
  if ("field" in expr) operands.push(JSON.stringify(expr.field));
  if ("table" in expr) operands.push(JSON.stringify(expr.table));
  if ("value_field" in expr) operands.push(JSON.stringify(expr.value_field));
  // Keyword operators are best displayed in their infix language form.
  if (expr.op === "and" || expr.op === "or")
    return `(${operands.join(` ${expr.op} `)})`;
  if (expr.op === "not") return `not (${operands[0]})`;
  return `${expr.op}(${operands.join(", ")})`;
}

// Replacing a clause keeps its stable root ID. Reparse a changed subtree without
// deriving identity from formula text or display order.
export function reviseExpression(
  old: LogicExpression | undefined,
  next: LogicExpression,
): LogicExpression {
  if (!old) return next;
  if ("args" in next && "args" in old && next.op === old.op)
    return {
      ...next,
      id: old.id,
      args: next.args.map((item, index) =>
        reviseExpression(old.args[index], item),
      ),
    };
  return { ...next, id: old.id };
}

type FormulaChange = { slot: string; before?: string; after?: string };

function formulaSlots(definition: LogicDefinition) {
  const slots = new Map<string, string>();
  for (const entry of definition.derived)
    slots.set(
      `Derived value ${entry.name} · ${entry.id}`,
      expressionSource(entry.expr),
    );
  for (const [field, expression] of Object.entries(definition.outputs))
    slots.set(`Final output ${field}`, expressionSource(expression));
  for (const row of definition.table?.rows ?? []) {
    slots.set(`Row ${row.id} condition`, expressionSource(row.when));
    for (const [field, expression] of Object.entries(row.outputs))
      slots.set(`Row ${row.id} output ${field}`, expressionSource(expression));
  }
  for (const [field, expression] of Object.entries(
    definition.table?.otherwise ?? {},
  ))
    slots.set(`Otherwise output ${field}`, expressionSource(expression));
  if (definition.table) slots.set("Decision table", "Enabled");
  return slots;
}

export function changedFormulas(
  before: LogicDefinition,
  after: LogicDefinition,
): FormulaChange[] {
  const previous = formulaSlots(before);
  const next = formulaSlots(after);
  return [...new Set([...previous.keys(), ...next.keys()])].flatMap((slot) => {
    const oldValue = previous.get(slot);
    const newValue = next.get(slot);
    return oldValue === newValue
      ? []
      : [{ slot, before: oldValue, after: newValue }];
  });
}

function validOutputLiteral(
  field: FieldSpec,
  expr: LogicExpression | undefined,
) {
  if (expr?.op !== "literal") return false;
  const expected = field.format ?? field.type;
  if (expr.type === "null" ? !field.nullable : expr.type !== expected)
    return false;
  try {
    checkPayload([field], { [field.name]: expr.value });
    return true;
  } catch {
    return false;
  }
}

export function canUseCommonOutput(
  table: NonNullable<LogicDefinition["table"]>,
  field: FieldSpec,
) {
  const otherwise = Object.hasOwn(table.otherwise, field.name)
    ? table.otherwise[field.name]
    : undefined;
  if (!otherwise)
    return table.rows.every((row) => !Object.hasOwn(row.outputs, field.name));
  return (
    validOutputLiteral(field, otherwise) &&
    table.rows.every((row) => {
      const expression = row.outputs[field.name];
      return (
        validOutputLiteral(field, expression) &&
        expressionSource(expression) === expressionSource(otherwise)
      );
    })
  );
}

export function canUseTableOutput(
  definition: LogicDefinition,
  field: FieldSpec,
) {
  return (
    !!definition.table &&
    validOutputLiteral(field, definition.outputs[field.name])
  );
}

export function moveOutputToTable(
  definition: LogicDefinition,
  field: FieldSpec,
): LogicDefinition {
  const { table, outputs } = definition;
  if (!table || !canUseTableOutput(definition, field)) return definition;
  const common = outputs[field.name];
  return {
    ...definition,
    outputs: Object.fromEntries(
      Object.entries(outputs).filter(([key]) => key !== field.name),
    ),
    table: {
      rows: table.rows.map((row) => ({
        ...row,
        outputs: {
          ...row.outputs,
          [field.name]: { ...common, id: newLogicId("expr") },
        },
      })),
      otherwise: { ...table.otherwise, [field.name]: common },
    },
  };
}

export function moveOutputToCommon(
  definition: LogicDefinition,
  field: FieldSpec,
  defaultExpression: LogicExpression,
): LogicDefinition {
  const { table } = definition;
  if (!table || !canUseCommonOutput(table, field)) return definition;
  const withoutField = (map: LogicDefinition["outputs"]) =>
    Object.fromEntries(
      Object.entries(map).filter(([key]) => key !== field.name),
    );
  return {
    ...definition,
    outputs: {
      ...definition.outputs,
      [field.name]: Object.hasOwn(table.otherwise, field.name)
        ? table.otherwise[field.name]
        : defaultExpression,
    },
    table: {
      rows: table.rows.map((row) => ({
        ...row,
        outputs: withoutField(row.outputs),
      })),
      otherwise: withoutField(table.otherwise),
    },
  };
}

export function setLogicPin(
  spec: Workflow,
  nodeId: string,
  frozen: LogicFrozen,
) {
  const node = spec.nodes.find((item) => item.id === nodeId);
  if (node?.kind !== "logic") return;
  const { id, version, digest } = frozen;
  node.logic = { id, version, digest };
  const names = new Set(frozen.definition.inputs.map((field) => field.name));
  node.bindings = Object.fromEntries(
    Object.entries(node.bindings).filter(([name]) => names.has(name)),
  );
  spec.schema_version = 4;
  spec.logic_definitions = { ...spec.logic_definitions, [digest]: frozen };
  pruneWorkflowPins(spec);
}

function keepUsed<T>(
  entries: Record<string, T> | undefined,
  digests: (string | undefined)[],
) {
  const used = new Set(digests.filter(Boolean));
  return Object.fromEntries(
    Object.entries(entries ?? {}).filter(([digest]) => used.has(digest)),
  );
}

export function pruneWorkflowPins(spec: Workflow) {
  if (spec.schema_version !== 4) return;
  spec.logic_definitions = keepUsed(
    spec.logic_definitions,
    spec.nodes.map((node) => node.logic?.digest),
  );
}

export function sameLogicValue(left: unknown, right: unknown) {
  return authoringWire(left) === authoringWire(right);
}

export function valueDefault(field: FieldSpec): JsonValue {
  if (field.enum?.length) return field.enum[0];
  if (field.type === "boolean") return false;
  if (field.type === "integer" || field.type === "number") return 0;
  if (field.type === "array") return [];
  if (field.type === "object")
    return Object.fromEntries(
      (field.properties ?? [])
        .filter((property) => property.required !== false)
        .map((property) => [property.name, valueDefault(property)]),
    );
  if (field.format === "date") return "2026-01-01";
  return field.format === "decimal" ? "0.00" : "";
}

export function logicValues(fields: FieldSpec[]) {
  return Object.fromEntries(
    fields
      .filter((field) => field.required !== false)
      .map((field) => [field.name, valueDefault(field)]),
  );
}
