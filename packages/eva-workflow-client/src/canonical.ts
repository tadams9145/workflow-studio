// Python's JSON digest distinguishes integer tokens from floating-point tokens.
const floatFields = new WeakMap<object, Set<string>>();

export function parseWireJson(source: string): unknown {
  type Reviver = (
    this: object,
    key: string,
    value: unknown,
    context?: { source?: string },
  ) => unknown;
  const parse = JSON.parse as (source: string, reviver: Reviver) => unknown;
  return parse(source, function (key, value, context) {
    if (
      typeof value === "number" &&
      context?.source &&
      /[.eE]/.test(context.source)
    ) {
      const fields = floatFields.get(this) ?? new Set<string>();
      fields.add(key);
      floatFields.set(this, fields);
    }
    return value;
  });
}

function codePointOrder(a: string, b: string): number {
  const left = [...a],
    right = [...b];
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const difference = left[i].codePointAt(0)! - right[i].codePointAt(0)!;
    if (difference) return difference;
  }
  return left.length - right.length;
}

function quote(value: string): string {
  return JSON.stringify(value).replace(
    /[\x7f-\uffff]/g,
    (character) =>
      "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0"),
  );
}

function numberText(value: number, floating: boolean): string {
  if (!floating && Number.isInteger(value)) return String(value);
  if (Object.is(value, -0)) return "-0.0";
  if (value !== 0 && Math.abs(value) < 0.0001) {
    const [mantissa, exponent] = value.toExponential().split("e");
    const power = Number(exponent);
    return (
      mantissa +
      "e" +
      (power < 0 ? "-" : "+") +
      String(Math.abs(power)).padStart(2, "0")
    );
  }
  return String(value) + (Number.isInteger(value) ? ".0" : "");
}

export function wireFloat(value: object, key: string): boolean {
  return floatFields.get(value)?.has(key) ?? false;
}

/** Record that a number is written with a fraction, as 50.0 is, and digested that way. */
export function markWireFloat(value: object, key: string): void {
  const fields = floatFields.get(value) ?? new Set<string>();
  fields.add(key);
  floatFields.set(value, fields);
}

/** A copy of some entries of an object in which each number keeps its written form. */
export function wireEntries<Value>(
  source: Record<string, Value>,
  keys: readonly string[],
): Record<string, Value> {
  const copy: Record<string, Value> = {};
  for (const key of keys) {
    copy[key] = source[key];
    if (wireFloat(source, key)) markWireFloat(copy, key);
  }
  return copy;
}

function encodeJson(
  value: unknown,
  preserveFloats: boolean,
  canonical: boolean,
): string {
  if (value === null || typeof value === "boolean") return String(value);
  const quoteString = canonical ? quote : JSON.stringify;
  if (typeof value === "string") return quoteString(value);
  if (typeof value === "number") return numberText(value, false);
  const fields = value as Record<string, unknown>;
  const child = (key: string, item: unknown): string => {
    if (typeof item !== "number")
      return encodeJson(item, preserveFloats, canonical);
    const floating = preserveFloats && wireFloat(fields, key);
    return canonical || (floating && Number.isInteger(item))
      ? numberText(item, floating)
      : String(item);
  };
  if (Array.isArray(value)) {
    const items = [];
    for (let index = 0; index < value.length; index++)
      items.push(child(String(index), value[index]));
    return "[" + items.join(",") + "]";
  }
  const keys = Object.keys(fields);
  if (canonical) keys.sort(codePointOrder);
  return (
    "{" +
    keys
      .map((key) => quoteString(key) + ":" + child(key, fields[key]))
      .join(",") +
    "}"
  );
}

export function canonicalJson(value: unknown, preserveFloats = true): string {
  return encodeJson(value, preserveFloats, true);
}

export function compactWireJson(value: unknown): string {
  return encodeJson(value, true, false);
}

/** A copy of plain JSON that shares nothing with it and keeps each number's written form. */
export function wireCopy<Value>(value: Value): Value {
  return parseWireJson(compactWireJson(value)) as Value;
}

export async function sha256(value: unknown): Promise<string> {
  const bytes = new TextEncoder().encode(canonicalJson(value));
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}
