import type { JsonValue } from "@/types";
import { parseWireJson } from "../../../packages/workflow-studio-client/src/canonical.js";
export const pretty = (value: unknown) => JSON.stringify(value, null, 2);
export function jsonObject(
  text: string,
  reviver?: Parameters<typeof JSON.parse>[1],
): Record<string, unknown> {
  const value: unknown = JSON.parse(text, reviver);
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new Error();
  return value as Record<string, unknown>;
}

export function readRunInput(text: string): Record<string, JsonValue> {
  try {
    const value = parseWireJson(text);
    return value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, JsonValue>)
      : {};
  } catch {
    return {};
  }
}

export const decodeDraft = async <T>(text: string): Promise<T> =>
  parseWireJson(text) as T;
