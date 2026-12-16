import { canonicalJson, wireFloat } from "./canonical.js";
import { StudioRequestError } from "./errors.js";
import type { FieldSpec, ValueSchema } from "./types.js";

export const namePattern = /^[a-z][a-z0-9_.-]{0,63}$/;
export const outputPattern = /^[a-z][a-z0-9_]{0,63}$/;
const encoder = new TextEncoder();
export type Data = Record<string, unknown>;

export function matches(value: unknown, pattern: RegExp): value is string {
  return typeof value === "string" && pattern.exec(value)?.[0] === value;
}

export function invalidRelease(
  message = "Invalid Studio release contract.",
): StudioRequestError {
  return new StudioRequestError(
    message,
    undefined,
    undefined,
    "invalid_response",
    "read_only",
  );
}

export function requireValid(condition: unknown): asserts condition {
  if (!condition) throw invalidRelease();
}

export function object(value: unknown, keys?: string, optional = ""): Data {
  requireValid(value && typeof value === "object" && !Array.isArray(value));
  const data = value as Data;
  if (keys !== undefined) {
    const required = keys.split(" ");
    const allowed = new Set([
      ...required,
      ...optional.split(" ").filter(Boolean),
    ]);
    requireValid(required.every((key) => Object.hasOwn(data, key)));
    requireValid(Object.keys(data).every((key) => allowed.has(key)));
  }
  return data;
}

export function array(value: unknown, max: number, min = 0): unknown[] {
  requireValid(
    Array.isArray(value) && value.length >= min && value.length <= max,
  );
  return value;
}

export function integer(
  data: object,
  key: string,
  value: unknown,
  min: number,
  max: number,
): boolean {
  return (
    typeof value === "number" &&
    Number.isSafeInteger(value) &&
    value >= min &&
    value <= max &&
    !wireFloat(data, key)
  );
}

export function boundedText(value: unknown, max: number, min = 0): boolean {
  return (
    typeof value === "string" &&
    [...value].length >= min &&
    [...value].length <= max
  );
}

export function scalar(value: unknown): boolean {
  return ["string", "number", "boolean"].includes(typeof value);
}

export function validDate(value: string): boolean {
  if (
    !matches(value, /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/) ||
    value.startsWith("0000")
  )
    return false;
  const parsed = Date.parse(value);
  return (
    Number.isFinite(parsed) &&
    new Date(parsed).toISOString().slice(0, 10) === value
  );
}

export class PayloadError extends Error {
  constructor(readonly field?: string) {
    super("Payload does not match its declared schema.");
  }
}

export function checkValue(
  schema: ValueSchema,
  value: unknown,
  floating: boolean,
  field?: string,
): void {
  if (value === null && schema.nullable) return;
  let valid = false;
  switch (schema.type) {
    case "string":
      valid =
        typeof value === "string" &&
        boundedText(value, 2000) &&
        (schema.format !== "date" || validDate(value)) &&
        (schema.format !== "decimal" ||
          matches(value, /^-?(0|[1-9][0-9]{0,17})\.[0-9]{1,6}$/));
      break;
    case "integer":
      valid = !floating && Number.isSafeInteger(value);
      break;
    case "number":
      valid =
        typeof value === "number" && Math.abs(value) <= Number.MAX_SAFE_INTEGER;
      break;
    case "boolean":
      valid = typeof value === "boolean";
      break;
    case "object":
      checkPayload(schema.properties ?? [], value, field);
      valid = true;
      break;
    case "array":
      valid = Array.isArray(value) && value.length <= (schema.max_items ?? 50);
      if (valid && Array.isArray(value))
        value.forEach((item, index) =>
          checkValue(
            schema.items!,
            item,
            wireFloat(value, String(index)),
            field,
          ),
        );
      break;
  }
  if (!valid || (schema.enum?.length && !schema.enum.includes(value as never)))
    throw new PayloadError(field);
}

function schemaSize(schema: ValueSchema): number {
  return (
    1 +
    (schema.properties ?? []).reduce(
      (count, field) => count + schemaSize(field),
      0,
    ) +
    (schema.items ? schemaSize(schema.items) : 0)
  );
}

export function checkPayload(
  fields: readonly FieldSpec[],
  value: unknown,
  parent?: string,
): void {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new PayloadError(parent);
  const data = value as Data;
  const declared = new Map(fields.map((field) => [field.name, field]));
  if (Object.keys(data).some((key) => !declared.has(key)))
    throw new PayloadError(parent);
  for (const field of fields) {
    if (Object.hasOwn(data, field.name))
      checkValue(
        field,
        data[field.name],
        wireFloat(data, field.name),
        parent ?? field.name,
      );
    else if (field.required !== false)
      throw new PayloadError(parent ?? field.name);
  }
  if (
    fields.reduce((count, field) => count + schemaSize(field), 0) > 64 ||
    encoder.encode(canonicalJson(data)).length > 16000
  )
    throw new PayloadError(parent);
}

export function fieldList(value: unknown, depth = 0, min = 0): number {
  const names = new Set<unknown>();
  let count = 0;
  for (const field of array(value, 12, min)) {
    const data = object(field);
    requireValid(!names.has(data.name));
    names.add(data.name);
    count += schema(field, depth, true);
  }
  requireValid(count <= 64);
  return count;
}

function schema(value: unknown, depth: number, field: boolean): number {
  requireValid(depth <= 4);
  const data = object(
    value,
    "type nullable enum format properties items max_items" +
      (field ? " name required" : ""),
  );
  if (field)
    requireValid(
      matches(data.name, namePattern) &&
        !["constructor", "prototype"].includes(data.name) &&
        typeof data.required === "boolean",
    );
  const type = data.type;
  requireValid(
    ["string", "number", "integer", "boolean", "object", "array"].includes(
      String(type),
    ) &&
      typeof type === "string" &&
      typeof data.nullable === "boolean",
  );
  requireValid(
    integer(data, "max_items", data.max_items, 1, 50) &&
      (type === "array" || data.max_items === 50),
  );
  requireValid((type === "array") === (data.items !== null));
  requireValid(
    data.format === null ||
      (type === "string" &&
        ["date", "decimal"].includes(data.format as string)),
  );
  const properties = fieldList(data.properties, depth + 1);
  requireValid(type === "object" || properties === 0);
  const choices = array(data.enum, 24);
  requireValid(new Set(choices).size === choices.length);
  if (choices.length) {
    requireValid(type !== "object" && type !== "array");
    choices.forEach((choice, index) => {
      requireValid(scalar(choice));
      checkValue(
        { type, format: data.format } as ValueSchema,
        choice,
        wireFloat(choices, String(index)),
      );
    });
  }
  const count =
    1 +
    properties +
    (data.items === null ? 0 : schema(data.items, depth + 1, false));
  requireValid(count <= 64);
  return count;
}

// Logic definitions retain the original field JSON. Resolve defaults for validation
// only, leaving the exact canonical content used by the definition digest intact.
export function logicFieldList(value: unknown): FieldSpec[] {
  function withDefaults(value: unknown, depth: number, field: boolean): Data {
    requireValid(depth <= 4);
    const raw = object(
      value,
      field ? "name" : undefined,
      "type nullable enum format properties items max_items required",
    );
    const allowed = [
      "type",
      "nullable",
      "enum",
      "format",
      "properties",
      "items",
      "max_items",
      ...(field ? ["name", "required"] : []),
    ];
    requireValid(Object.keys(raw).every((key) => allowed.includes(key)));
    requireValid(!wireFloat(raw, "max_items"));
    const data: Data = {
      type: "string",
      nullable: false,
      enum: [],
      format: null,
      properties: [],
      items: null,
      max_items: 50,
      ...(field ? { required: true } : {}),
      ...raw,
    };
    data.properties = array(data.properties, 12).map((child) =>
      withDefaults(child, depth + 1, true),
    );
    if (data.items !== null)
      data.items = withDefaults(data.items, depth + 1, false);
    return data;
  }
  const fields = array(value, 12).map((raw) => withDefaults(raw, 0, true));
  fieldList(fields);
  requireValid(fields.every(({ name }) => safeLogicField(name)));
  return fields as FieldSpec[];
}

export function safeLogicField(value: unknown): value is string {
  return (
    matches(value, outputPattern) &&
    value !== "constructor" &&
    value !== "prototype"
  );
}
