import { callerRequest } from "./application-paths.js";
import { StudioRequestError } from "./errors.js";
import type { Client } from "./index.js";
import {
  getVerifiedShape,
  invalidRelease,
  matches,
  parseReleaseDocument,
  prepareReleaseContract,
  releaseIdPattern,
  verifyReleaseContract,
} from "./release-contract.js";
import type { ReleaseContract, WorkflowShape } from "./release-contract.js";
import { integer, object } from "./schema-wire.js";

type NoReplacement = { replacement_id: null; replacement_version: null };
type Replacement = { replacement_id: string; replacement_version: number };
const inactiveReasons = ["published", "suspended", "declined", "retired"] as const;
export type ReleaseEligibility = {
  workflow_id: string;
  release_id: string;
  release_digest: string;
} & (
  | ({ eligible: true; reason: "active" } & NoReplacement)
  | ({ eligible: false; reason: "pricing_source_unavailable" } & NoReplacement)
  | ({
      eligible: false;
      reason: (typeof inactiveReasons)[number];
    } & (Replacement | NoReplacement))
);

/** Both bindings verify the frozen material once. Eligibility is always a fresh read. */
export function releaseBinding(
  client: Client,
  source: string | ReleaseContract,
  verifyProtocol?: (contract: ReleaseContract) => Promise<void>,
) {
  let contract: ReleaseContract;
  let shape: WorkflowShape;
  let verification: Promise<void> | undefined;
  const fromText = typeof source === "string";
  if (fromText) {
    try {
      ({ contract, shape } = prepareReleaseContract(parseReleaseDocument(source)));
    } catch {
      throw invalidRelease();
    }
  } else {
    contract = source;
    shape = getVerifiedShape(contract);
  }
  const release = contract.release;
  async function verifyOnce(): Promise<void> {
    if (fromText) await verifyReleaseContract(contract, shape);
    await verifyProtocol?.(contract);
  }
  const verify = () => (verification ??= verifyOnce());

  async function verifyForWrite(requestKey: string): Promise<void> {
    try {
      await verify();
    } catch {
      throw new StudioRequestError(
        "Could not verify the pinned Studio release.",
        undefined,
        requestKey,
        "invalid_response",
        "not_sent",
      );
    }
  }

  async function checkRelease(): Promise<ReleaseEligibility> {
    await verify();
    const path = `/api/releases/${release.id}/eligibility?workflow_id=${release.workflow_id}`;
    const data = object(
      await client[callerRequest](path),
      "workflow_id release_id release_digest eligible reason replacement_id replacement_version",
    );
    const none = data.replacement_id === null && data.replacement_version === null;
    const inactive = inactiveReasons.some((reason) => reason === data.reason);
    if (
      data.workflow_id !== release.workflow_id ||
      data.release_id !== release.id ||
      data.release_digest !== release.digest ||
      data.eligible !== (data.reason === "active") ||
      (!inactive && data.reason !== "active" && data.reason !== "pricing_source_unavailable") ||
      (!none &&
        (!inactive ||
          !matches(data.replacement_id, releaseIdPattern) ||
          data.replacement_id === release.id ||
          data.replacement_version === release.version ||
          !integer(
            data,
            "replacement_version",
            data.replacement_version,
            1,
            Number.MAX_SAFE_INTEGER,
          )))
    )
      throw invalidRelease("Invalid eligibility for the pinned Studio release.");
    return data as ReleaseEligibility;
  }

  return { release, shape, verify, verifyForWrite, checkRelease };
}
