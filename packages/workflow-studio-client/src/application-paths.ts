import { isEventPath } from "./events.js";
import { matches } from "./schema-wire.js";

// Internal access for bindings. Do not expose a general-purpose HTTP method on Client.
export const callerRequest = Symbol("Studio caller request");
export const pricingRequests = "/api/pricing-review/v2/requests";
export const pricingReference = /^adm-[a-f0-9]{32}$/;
const byKey = pricingRequests + "/by-key/";

export function pricingKey(value: unknown): value is string {
  return matches(value, /^[A-Za-z0-9_.:-]{1,128}$/);
}

/** Tilde is outside the key alphabet. URLs normalize even percent-encoded dot segments. */
export function pricingKeyPath(key: string): string {
  return byKey + (key === "." ? "~1" : key === ".." ? "~2" : key);
}

function keySegment(value: string): boolean {
  return (
    value === "~1" ||
    value === "~2" ||
    (pricingKey(value) && value !== "." && value !== "..")
  );
}

/** The complete paths that may receive an application bearer, including query order. */
export function isApplicationPath(path: string, method: string): boolean {
  if (typeof path !== "string") return false;
  if (method === "GET") {
    if (path.startsWith("/api/runs/"))
      return matches(path, /^\/api\/runs\/run_[a-f0-9]{24}$/) || isEventPath(path);
    if (path.startsWith(byKey)) return keySegment(path.slice(byKey.length));
    return (
      matches(path, /^\/api\/submissions\/by-key\/[A-Za-z0-9_-]{8,80}$/) ||
      matches(
        path,
        /^\/api\/releases\/rel_[a-f0-9]{24}\/eligibility\?workflow_id=[a-z][a-z0-9_.-]{0,63}$/,
      ) ||
      matches(path, /^\/api\/pricing-review\/v2\/requests\/adm-[a-f0-9]{32}\/status$/) ||
      matches(
        path,
        /^\/api\/pricing-review\/v2\/requests\/adm-[a-f0-9]{32}\/result\?release_id=rel_[a-f0-9]{24}$/,
      )
    );
  }
  if (method !== "POST") return false;
  if (path.startsWith(byKey) && path.endsWith("/give-up"))
    return keySegment(path.slice(byKey.length, -"/give-up".length));
  return (
    path === "/api/submissions" ||
    path === "/api/submissions/by-key/give-up" ||
    path === pricingRequests
  );
}
