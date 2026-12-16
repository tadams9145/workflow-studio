import {
  canonicalJson,
  wireFloat,
} from "../../packages/workflow-studio-client/src/canonical.js";
import {
  checkPayload,
  parseReleaseJson,
  PayloadError,
} from "../../packages/workflow-studio-client/src/release-contract.js";
import type { FieldSpec, ValueSchema, Workflow } from "./types";

export const inputTypes = [
  "string",
  "integer",
  "number",
  "boolean",
  "object",
  "array",
] as const;
const reserved = new Set(["__proto__", "prototype", "constructor"]);

export function validWorkflowId(value: string): boolean {
  return /^[a-z][a-z0-9_.-]{0,63}$/.exec(value)?.[0] === value;
}

export function newWorkflow(
  id: string,
  name: string,
  description: string,
): Workflow {
  return {
    id,
    name,
    description,
    schema_version: 1,
    inputs: [],
    example_input: {},
    nodes: [
      {
        id: "result",
        kind: "publish",
        label: "Save result",
        bindings: {},
        operation: null,
        equals: null,
        position: { x: 50, y: 0 },
      },
    ],
    edges: [],
  };
}

export function parseAuthoringJson(text: string, message: string): unknown {
  try {
    return parseReleaseJson(text, 65536);
  } catch {
    throw new Error(message);
  }
}

function hasUnpairedSurrogate(value: unknown): boolean {
  if (typeof value === "string") return /[\uD800-\uDFFF]/u.test(value);
  return (
    !!value &&
    typeof value === "object" &&
    Object.values(value).some(hasUnpairedSurrogate)
  );
}

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function objectKeys(
  value: unknown,
  keys: readonly string[],
  label: string,
): Record<string, unknown> {
  if (!record(value) || Object.keys(value).some((key) => !keys.includes(key))) {
    throw new Error(`${label} must be an object with declared schema options.`);
  }
  return value;
}

const valueKeys = [
  "type",
  "nullable",
  "enum",
  "format",
  "properties",
  "items",
  "max_items",
];
const fieldKeys = [...valueKeys, "name", "required"];

export function parseInputFields(value: unknown): FieldSpec[] {
  let count = 0;

  function fields(items: unknown, depth: number, label: string): FieldSpec[] {
    if (!Array.isArray(items) || items.length > 12) {
      throw new Error(`${label} supports up to 12 fields.`);
    }
    const names = new Set<string>();
    return items.map((item, index) => {
      const data = objectKeys(item, fieldKeys, `${label} field ${index + 1}`);
      const { name, required = true } = data;
      if (
        typeof name !== "string" ||
        !validWorkflowId(name) ||
        reserved.has(name)
      ) {
        throw new Error(
          `${label} field ${index + 1} needs a valid field name.`,
        );
      }
      if (names.has(name))
        throw new Error(`${label} contains duplicate field names.`);
      if (typeof required !== "boolean")
        throw new Error(`${label} has an invalid required flag.`);
      names.add(name);
      return { ...schema(data, depth, name), name, required };
    });
  }

  function schema(
    data: Record<string, unknown>,
    depth: number,
    label: string,
  ): ValueSchema {
    count++;
    if (depth > 4 || count > 64) {
      throw new Error(
        "Use up to four nested levels and 64 schema fields in total.",
      );
    }
    const {
      type = "string",
      nullable = false,
      format = null,
      properties = [],
      items = null,
      max_items = 50,
    } = data;
    const choices = Object.hasOwn(data, "enum") ? data.enum : [];
    if (
      !inputTypes.includes(type as ValueSchema["type"]) ||
      typeof nullable !== "boolean"
    ) {
      throw new Error(`${label} has an invalid type or nullable flag.`);
    }
    if (
      format !== null &&
      (type !== "string" || (format !== "date" && format !== "decimal"))
    ) {
      throw new Error(
        `${label} can use date or decimal format on string values.`,
      );
    }
    if (
      typeof max_items !== "number" ||
      !Number.isInteger(max_items) ||
      wireFloat(data, "max_items") ||
      max_items < 1 ||
      max_items > 50 ||
      (type !== "array" && max_items !== 50)
    ) {
      throw new Error(`${label} can set an array limit from 1 to 50.`);
    }
    if ((type === "array") !== (items !== null)) {
      throw new Error(`${label} requires an item schema for arrays only.`);
    }
    const nested = fields(properties, depth + 1, label);
    if (type !== "object" && nested.length)
      throw new Error(`${label} can declare properties on objects only.`);
    const base: ValueSchema = {
      type: type as ValueSchema["type"],
      nullable,
      format,
      properties: nested,
      items:
        items === null
          ? null
          : schema(
              objectKeys(items, valueKeys, `${label} items`),
              depth + 1,
              `${label} items`,
            ),
      max_items,
    };
    if (
      !Array.isArray(choices) ||
      choices.length > 24 ||
      new Set(choices).size !== choices.length ||
      (choices.length && (type === "array" || type === "object"))
    ) {
      throw new Error(`${label} supports up to 24 distinct scalar choices.`);
    }
    for (const [index, choice] of choices.entries()) {
      try {
        if (
          hasUnpairedSurrogate(choice) ||
          (type === "integer" && wireFloat(choices, String(index)))
        )
          throw new Error();
        checkPayload([{ ...base, nullable: false, name: "choice" }], {
          choice,
        });
      } catch {
        throw new Error(
          `${label} choices must match its declared type and format.`,
        );
      }
    }
    return { ...base, enum: choices };
  }

  return fields(value, 0, "Workflow inputs");
}

export function checkExample(
  fields: FieldSpec[],
  text: string,
): Workflow["example_input"] {
  const value = parseAuthoringJson(
    text,
    "Enter a valid example JSON object with unique keys.",
  );
  try {
    if (hasUnpairedSurrogate(value)) throw new Error();
    checkPayload(fields, value);
  } catch (error) {
    const field = error instanceof PayloadError ? error.field : undefined;
    throw new Error(
      field
        ? `The example value for ${field} must match its declared type, format and required status.`
        : "Use an example object with declared fields and a maximum encoded size of 16,000 bytes.",
    );
  }
  return value as Workflow["example_input"];
}

function bindingSchema(
  fields: FieldSpec[],
  field: string,
  path: string[],
): FieldSpec | undefined {
  let current = fields.find((item) => item.name === field);
  for (const part of path) {
    if (current?.type !== "object" || current.nullable) return undefined;
    current = current.properties?.find((item) => item.name === part);
  }
  return current;
}

export function missingInputMappings(
  spec: Workflow,
  fields: FieldSpec[],
): string[] {
  return spec.nodes.flatMap((node) =>
    Object.entries(node.bindings)
      .filter(
        ([, binding]) =>
          binding.source === "input" &&
          bindingSchema(spec.inputs, binding.field, binding.path ?? []) &&
          !bindingSchema(fields, binding.field, binding.path ?? []),
      )
      .map(
        ([target, binding]) =>
          `${node.label} · ${target} → ${[binding.field, ...(binding.path ?? [])].join(" → ")}`,
      ),
  );
}

export function inputSchemaVersion(
  version: Workflow["schema_version"],
  fields: FieldSpec[],
): Workflow["schema_version"] {
  return version === 1 &&
    fields.some(
      (field) =>
        field.type === "object" ||
        field.type === "array" ||
        field.nullable ||
        field.required === false ||
        field.enum?.length ||
        field.format,
    )
    ? 2
    : version;
}

// The shared wire encoder retains integer-looking float tokens for number fields.
export function authoringWire(value: unknown, preserveFloats = true): string {
  return canonicalJson(value, preserveFloats);
}

export function formatAuthoringJson(value: unknown): string {
  const wire = authoringWire(value);
  return wire === authoringWire(value, false)
    ? JSON.stringify(value, null, 2)
    : wire;
}
