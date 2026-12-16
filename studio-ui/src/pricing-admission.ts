import { parseReleaseContract } from "../../packages/workflow-studio-client/src/release-contract";
import {
  admissionReference,
  pricingKeyStatus,
  pricingStatus,
  type PricingRequestStatus,
} from "../../packages/workflow-studio-client/src/pricing-wire";
import {
  pricingV2Root,
  pricingV2RunId,
  requestStateWords,
  sourceRequestId,
  type PricingV2Sent,
  type PricingV2Workflow,
} from "./pricing-v2";
import { admissionMode } from "./type-request";
import {
  readTypeDetail,
  type TypesApi,
  type WorkflowType,
} from "./workflow-types";

const path = `${pricingV2Root}/requests`;
const releaseId = /^rel_[a-f0-9]{24}$/;
const referenceId = /^adm-[a-f0-9]{32}$/;
const digest = /^[a-f0-9]{64}$/;
const workflowId = /^[a-z][a-z0-9_.-]{0,63}$/;
const keyId = /^ui-[a-f0-9-]{36}$/;
const matches = (pattern: RegExp, value: unknown): value is string =>
  typeof value === "string" && pattern.exec(value)?.[0] === value;

export type PricingApi = <T>(
  path: string,
  method?: string,
  body?: unknown,
  decode?: (text: string) => Promise<T>,
) => Promise<T>;

export function readPricingWorkflows(value: unknown): PricingV2Workflow[] {
  if (
    !Array.isArray(value) ||
    !value.every(
      (row) =>
        matches(workflowId, row?.workflow_id) &&
        matches(releaseId, row.release_id) &&
        typeof row.name === "string",
    ) ||
    new Set(value.map((row) => row.workflow_id)).size !== value.length
  )
    throw new Error("Invalid pricing workflow list.");
  return value;
}

export function readPricingRequests(value: unknown): PricingV2Sent[] {
  if (
    !Array.isArray(value) ||
    !value.every(
      (row) =>
        matches(referenceId, row?.reference) &&
        matches(sourceRequestId, row.request_id) &&
        (row.code == null ||
          (row.state === "refused" &&
            ["source_wait_expired", "request_not_available"].includes(
              row.code,
            ))) &&
        (row.state === "admitted"
          ? matches(pricingV2RunId, row.run_id) &&
            typeof row.existing === "boolean" &&
            [
              "queued",
              "held",
              "in_review",
              "approved",
              "returned",
              "expired",
              "closed",
              "retained",
            ].includes(row.run_status) &&
            (row.reason === undefined || typeof row.reason === "string")
          : ["being_admitted", "refused"].includes(row.state) &&
            row.run_status == null &&
            row.run_id == null &&
            row.reason == null),
    ) ||
    new Set(value.map((row) => row.reference)).size !== value.length
  )
    throw new Error("Invalid pricing request list.");
  return value;
}

/** Resolve just the selected release. A draft can be newer than its active
 * version, so choose the examples from the active pack, never the draft's cases. */
export async function pricingOffer(
  api: PricingApi,
  workflow: PricingV2Workflow,
  type?: WorkflowType,
) {
  const { release } = await api(
    `/releases/${workflow.release_id}/contract`,
    "GET",
    undefined,
    parseReleaseContract,
  );
  const pin = release.material.spec.certified_type;
  if (
    !pin ||
    release.id !== workflow.release_id ||
    release.workflow_id !== workflow.workflow_id ||
    !matches(digest, release.digest) ||
    admissionMode({ pin, definition: release.material.certified_type }) !==
      "pricing"
  )
    throw new Error("The active release does not accept source requests.");
  const pack =
    type?.pin.digest === pin.digest
      ? type
      : await readTypeDetail(api, `${pin.id}@${pin.version}`);
  if (
    pack.pin.digest !== pin.digest ||
    pack.pin.id !== pin.id ||
    pack.pin.version !== pin.version ||
    admissionMode(pack) !== "pricing"
  )
    throw new Error("The active pricing type could not be verified.");
  if (!Array.isArray(pack.cases) || pack.cases.length !== 6)
    throw new Error("The six pricing examples are unavailable.");
  const examples = pack.cases.map(({ name, form }) => {
    if (!matches(sourceRequestId, form?.request_id) || typeof name !== "string")
      throw new Error("Invalid pricing example.");
    return { value: form.request_id, label: name.replaceAll("-", " ") };
  });
  if (new Set(examples.map((item) => item.value)).size !== examples.length)
    throw new Error("Duplicate pricing example.");
  return {
    ...workflow,
    release_digest: release.digest,
    typeVersion: pin.version,
    examples,
  };
}
export type PricingOffer = Awaited<ReturnType<typeof pricingOffer>>;
export type PricingCheck =
  | { status: PricingRequestStatus; warning?: string }
  | { status?: never; warning: string };

type Intent = {
  workflow_id: string;
  request_id: string;
  release_id: string;
  release_digest: string;
  key: string;
  reference?: string;
};
type StorageArea = Pick<Storage, "getItem" | "setItem" | "removeItem">;
const storageKey = "workflow-studio.pricing-request.v1";

function availableStorage() {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

function validIntent(value: Intent): boolean {
  return (
    matches(workflowId, value?.workflow_id) &&
    matches(sourceRequestId, value.request_id) &&
    matches(releaseId, value.release_id) &&
    matches(digest, value.release_digest) &&
    matches(keyId, value.key) &&
    (value.reference === undefined || matches(referenceId, value.reference))
  );
}

export const unusedKey =
  "No record yet. The original request may still arrive. Keep the same key.";
const uncertain = "Studio could not confirm this request. Keep the same key.";
const storageFailure = "Session storage is unavailable. Nothing was sent.";

/** One unfinished send per tab. Acknowledgement, not admission, frees the form.
 * Keep the latest reference through reload even when the list read fails. */
export class PricingSubmission {
  constructor(private storage: StorageArea | undefined = availableStorage()) {}
  private owner = "";
  private current: Intent | null = null;
  private listeners = new Set<() => void>();
  snapshot = () => this.current;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  private show(intent: Intent | null) {
    this.current = intent;
    for (const notify of this.listeners) notify();
  }

  // A pending identity exchange may still be refused. Forget in-memory data
  // now and reconcile storage only after the new session has been confirmed.
  disconnect() {
    this.owner = "";
    this.show(null);
  }

  confirm(team: string, subject: string, allowed: boolean) {
    // Denial hides this person's intent. Only an identity change clears it.
    const identity = team && subject ? JSON.stringify([team, subject]) : "";
    this.owner = allowed ? identity : "";
    let intent = null;
    try {
      const raw = this.storage?.getItem(storageKey);
      if (raw) {
        const saved = JSON.parse(raw);
        if (
          identity &&
          saved?.owner === identity &&
          validIntent(saved.intent)
        ) {
          if (allowed) intent = saved.intent;
        } else this.storage?.removeItem(storageKey);
      }
    } catch {
      // Never send over an unreadable recovery record.
      this.storage = undefined;
    }
    this.show(intent);
  }

  private save(intent: Intent | null) {
    if (!this.owner || !this.storage) throw new Error(storageFailure);
    try {
      if (intent)
        this.storage.setItem(
          storageKey,
          JSON.stringify({ owner: this.owner, intent }),
        );
      else this.storage.removeItem(storageKey);
    } catch {
      throw new Error(storageFailure);
    }
    this.show(intent);
  }

  async submit(api: TypesApi, offer: PricingOffer, request_id: string) {
    if (this.current && !this.current.reference) return;
    const intent = {
      workflow_id: offer.workflow_id,
      release_id: offer.release_id,
      release_digest: offer.release_digest,
      request_id,
      key: `ui-${crypto.randomUUID()}`,
    };
    if (!validIntent(intent))
      throw new Error("Check the pricing request before sending it.");
    this.save(intent);
    return this.send(api, intent, false);
  }

  async retry(api: TypesApi) {
    if (this.current && !this.current.reference)
      return this.send(api, this.current, true);
  }

  private async send(api: TypesApi, intent: Intent, retry: boolean) {
    const { workflow_id, release_id, request_id, key } = intent;
    let reference;
    try {
      reference = admissionReference(
        await api(path, "POST", {
          workflow_id,
          release_id,
          request_id,
          key,
        }),
      );
    } catch (failure) {
      if (this.current !== intent) return;
      if (
        !retry &&
        (failure as { outcome?: unknown })?.outcome === "rejected"
      ) {
        this.save(null);
        return "Studio refused this request. Check the active release and your permissions.";
      }
      return uncertain;
    }
    if (this.current !== intent) return;
    return this.acknowledge(intent, reference);
  }

  private acknowledge(intent: Intent, reference: string) {
    const known = { ...intent, reference };
    try {
      this.save(known);
    } catch {
      this.show(known);
      return "Studio received the request. Save the reference before leaving this page.";
    }
  }

  async recover(api: TypesApi, closeUnused = false) {
    const result = await this.check(api, closeUnused);
    if (!result?.status || result.warning) return result?.warning;
    return `Request ${result.status.request_id} is ${requestStateWords(result.status)}.`;
  }

  async check(
    api: TypesApi,
    closeUnused = false,
  ): Promise<PricingCheck | undefined> {
    const intent = this.current;
    if (!intent || (closeUnused && intent.reference)) return;
    const release = {
      id: intent.release_id,
      workflow_id: intent.workflow_id,
      digest: intent.release_digest,
    };
    const lookup = intent.reference
      ? `${intent.reference}/status`
      : `by-key/${intent.key}`;
    try {
      const answer = closeUnused
        ? await api(`${path}/${lookup}/give-up`, "POST")
        : await api(`${path}/${lookup}`);
      if (this.current !== intent) return;
      const status = intent.reference
        ? pricingStatus(answer, release, intent.request_id, intent.reference)
        : pricingKeyStatus(answer, release, intent.request_id);
      if (status.state === "unrecorded")
        return { warning: closeUnused ? uncertain : unusedKey };
      if (status.state === "abandoned") {
        this.save(null);
        return {
          warning:
            "Studio closed this unused request key. You can start a new request.",
        };
      }
      const warning = intent.reference
        ? undefined
        : this.acknowledge(intent, status.reference);
      return { status, warning };
    } catch (error) {
      if (this.current !== intent) return;
      const code = (error as { code?: unknown })?.code;
      return {
        warning:
          code === "pricing_release_mismatch" ||
          code === "pricing_request_mismatch"
            ? "The response does not match this request and release. Keep the same key."
            : uncertain,
      };
    }
  }
}
