/**
 * What the Access view sends and shows (`06-SPECS.md` sections 3.1, 3.3 and 3.6). The server
 * decides every right and refusal; these helpers only shape what a release owner typed, so a
 * mistake is named before anything is sent.
 */

export type GrantableType = {
  id: string;
  label: string;
  scope: string;
  values: string[];
};

export type ScopeGrant = {
  subject: string;
  type_id: string;
  scope: string;
  values: string[];
  changed_by: string;
  changed_at: string;
};

export type CallingApplication = {
  object_id: string;
  display_name: string;
  workflow_ids: string[];
  changed_by: string;
  changed_at: string;
};

export type CallerBlock = {
  object_id: string;
  blocked: boolean;
  changed_by: string;
  changed_at: string;
};

const OBJECT_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const SUBJECT = /^[a-z0-9][a-z0-9-]{0,63}$/;
const SCOPE_VALUE = /^[A-Z0-9][A-Z0-9_-]{0,31}$/;
const WORKFLOW = /^[a-z][a-z0-9_.-]{0,63}$/;

export type Parsed<T> = { ok: true; value: T } | { ok: false; message: string };

export type ApplicationField = "app-id" | "app-name" | "app-workflows";

type ParsedApplication =
  | { ok: true; value: { objectId: string; body: { display_name: string; workflow_ids: string[] } } }
  | { ok: false; message: string; field: ApplicationField };

/** An object ID as Entra writes it, in lower case. Locally a fixture role ID is accepted too. */
export function parseSubject(text: string, allowLocal: boolean): Parsed<string> {
  const value = text.trim().toLowerCase();
  if (OBJECT_ID.test(value)) return { ok: true, value };
  if (allowLocal && SUBJECT.test(value)) return { ok: true, value };
  return {
    ok: false,
    message: allowLocal
      ? "Enter an object ID, or a local fixture role such as requester."
      : "Enter the object ID of the person or application.",
  };
}

/** "All" or a list of named values, such as divisions. */
export function parseScopeValues(text: string, all: boolean): Parsed<string[]> {
  if (all) return { ok: true, value: ["*"] };
  const values = [...new Set(text.split(/[\s,]+/).filter(Boolean).map((v) => v.toUpperCase()))];
  if (values.length === 0) return { ok: false, message: "Name at least one value, or grant all." };
  if (values.length > 32) return { ok: false, message: "Grant at most 32 named values." };
  const bad = values.find((v) => !SCOPE_VALUE.test(v));
  if (bad) return { ok: false, message: `"${bad}" is not a scope value.` };
  return { ok: true, value: values };
}

export function parseApplication(
  objectId: string,
  displayName: string,
  workflows: string,
): ParsedApplication {
  const subject = parseSubject(objectId, false);
  if (!subject.ok) return { ...subject, field: "app-id" };
  const name = displayName.trim();
  if (!name || name.length > 80 || /[\x00-\x1f]/.test(name)) {
    return { ok: false, field: "app-name", message: "Give the application a display name of up to 80 characters." };
  }
  const ids = [...new Set(workflows.split(/[\s,]+/).filter(Boolean))];
  if (ids.length === 0 || ids.length > 50) {
    return { ok: false, field: "app-workflows", message: "Name between 1 and 50 workflows it may use." };
  }
  const bad = ids.find((id) => !WORKFLOW.test(id));
  if (bad) return { ok: false, field: "app-workflows", message: `"${bad}" is not a workflow ID.` };
  return { ok: true, value: { objectId: subject.value, body: { display_name: name, workflow_ids: ids } } };
}

/** Stored grants remain removable when a type, scope or individual value is withdrawn. */
export function describeGrantValues(grant: ScopeGrant, kind: GrantableType | undefined): string {
  const offered = kind?.id === grant.type_id && kind.scope === grant.scope ? kind.values : [];
  if (grant.values.includes("*")) {
    return grant.values.length === 1 && offered.length ? "All" : "All (unavailable)";
  }
  return grant.values
    .map((value) => offered.includes(value) ? value : `${value} (unavailable)`)
    .join(", ");
}

export const accessPaths = {
  grants: "/access/scope-grants",
  grant: (typeId: string, subject: string) =>
    `/access/scope-grants/${encodeURIComponent(typeId)}/${encodeURIComponent(subject)}`,
  applications: "/access/applications",
  application: (objectId: string) => `/access/applications/${encodeURIComponent(objectId)}`,
  blocks: "/access/blocks",
  block: (objectId: string) => `/access/blocks/${encodeURIComponent(objectId)}`,
  types: "/access/scope-types",
};
