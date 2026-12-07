/** Synthetic case coordination, separate from immutable generated workflow clients. */
import { bindWorkflow } from "./bound-workflow.js";
import { canonicalJson, sha256 } from "./canonical.js";
import { isFinanceWorkflow } from "./dependency-contract.js";
import { invalidRequest, StudioRequestError } from "./errors.js";
import {
  acrIdPattern,
  caseList,
  caseSnapshot,
  claim,
  cursorPattern,
  downstreamPage,
  downstreamSnapshot,
  isRecord,
  policyView,
} from "./finance-models.js";
import type { JsonRecord, Validator } from "./finance-models.js";
import type { Client } from "./index.js";
import { matches } from "./release-contract.js";
import { jsonData } from "./wire.js";

function identifier(value: unknown, pattern = acrIdPattern): void {
  if (!matches(value, pattern))
    throw invalidRequest("Invalid Finance identifier.");
}

function invalidResponse(requestKey?: string): StudioRequestError {
  return new StudioRequestError(
    "Invalid Finance response shape, identity or evidence.",
    undefined,
    requestKey,
    "invalid_response",
    requestKey === undefined ? "read_only" : "unknown",
  );
}

type Verify = (value: JsonRecord) => boolean | Promise<boolean>;

export class FinanceClient {
  constructor(private readonly client: Client) {}

  private async request(
    method: "GET" | "POST" | "PUT",
    path: string,
    validate: Validator,
    body?: JsonRecord,
    verify?: Verify,
    recovery?: boolean,
  ): Promise<JsonRecord> {
    const key = body?.request_key;
    if (body !== undefined) identifier(key, /^[A-Za-z0-9_-]{8,80}$/);
    const requestKey = typeof key === "string" ? key : undefined;
    let raw: unknown;
    try {
      raw = await this.client.financeRequest(method, path, body, { recovery });
    } catch (error) {
      if (!(error instanceof StudioRequestError))
        throw invalidResponse(requestKey);
      error.requestKey = requestKey;
      throw error;
    }
    try {
      if (!isRecord(raw) || !validate(raw) || (verify && !(await verify(raw))))
        throw invalidResponse(requestKey);
      return raw;
    } catch {
      throw invalidResponse(requestKey);
    }
  }

  policy(): Promise<JsonRecord> {
    return this.request(
      "GET",
      "/policy",
      policyView,
      undefined,
      async (value) => (await sha256(value.policy)) === value.digest,
    );
  }

  cases(): Promise<JsonRecord> {
    return this.request("GET", "/cases", caseList);
  }

  case(acrId: string): Promise<JsonRecord> {
    identifier(acrId);
    return this.request(
      "GET",
      `/cases/${acrId}`,
      caseSnapshot,
      undefined,
      (value) => value.acr_id === acrId,
    );
  }

  updateCase(
    acrId: string,
    dossier: JsonRecord,
    options: {
      expectedGeneration: number;
      requestKey: string;
      reason?: string;
      recovery?: boolean;
    },
  ): Promise<JsonRecord> {
    identifier(acrId);
    const { expectedGeneration, requestKey, reason } = options;
    if (!Number.isSafeInteger(expectedGeneration) || expectedGeneration < 0)
      throw invalidRequest("Use a nonnegative case generation.");
    try {
      jsonData(dossier);
    } catch {
      throw invalidRequest("Use a JSON Finance source dossier.");
    }
    const docket = canonicalJson(dossier);
    return this.request(
      "PUT",
      `/cases/${acrId}`,
      caseSnapshot,
      {
        dossier,
        expected_generation: expectedGeneration,
        request_key: requestKey,
        ...(reason === undefined ? {} : { reason }),
      },
      (value) =>
        value.acr_id === acrId &&
        (value.generation === expectedGeneration ||
          value.generation === expectedGeneration + 1) &&
        canonicalJson(value.dossier) === docket,
      options.recovery,
    );
  }

  private async verifyClaim(value: JsonRecord): Promise<boolean> {
    if (
      !isRecord(value.fields) ||
      value.fields.acr_id !== value.acr_id ||
      value.fields.recommendation !== value.recommendation ||
      (await sha256(value.fields)) !== value.result_digest
    )
      return false;
    const contract = await this.client.getReleaseContract(
      value.release_id as string,
    );
    if (!isFinanceWorkflow(contract.release.workflow_id)) return false;
    const run = await bindWorkflow(this.client, contract)
      .reopen(value.run_id as string)
      .inspect();
    const dossier = run.inputs.dossier;
    if (
      run.status !== "completed" ||
      run.result?.review !== "approved" ||
      run.approval?.review_id !== value.review_id ||
      run.approval?.packet_digest !== value.packet_digest ||
      run.inputs.generation !== value.generation ||
      !isRecord(dossier) ||
      dossier.acr_id !== value.acr_id ||
      (await sha256(run.result.fields)) !== value.result_digest
    )
      return false;
    const review = await this.client.getReview(value.review_id as string);
    return (
      review.status === "approved" &&
      review.decision?.id === value.decision_id &&
      review.packet_digest === value.packet_digest
    );
  }

  consume(
    runId: string,
    options: { requestKey: string; recovery?: boolean },
  ): Promise<JsonRecord> {
    identifier(runId, /^run_[a-f0-9]{24}$/);
    return this.request(
      "POST",
      `/runs/${runId}/consume`,
      claim,
      { request_key: options.requestKey },
      (value) => value.run_id === runId && this.verifyClaim(value),
      options.recovery,
    );
  }

  appendEvent(
    acrId: string,
    event: JsonRecord,
    options: { requestKey: string; recovery?: boolean },
  ): Promise<JsonRecord> {
    identifier(acrId);
    const body: JsonRecord = { ...event, request_key: options.requestKey };
    return this.request(
      "POST",
      `/cases/${acrId}/events`,
      downstreamSnapshot,
      body,
      (value) =>
        ["revision", "sequence", "status", "source_time"].every(
          (field) => value[field] === body[field],
        ),
      options.recovery,
    );
  }

  events(
    acrId: string,
    options: { cursor?: string; limit?: number } = {},
  ): Promise<JsonRecord> {
    identifier(acrId);
    const limit = options.limit ?? 40;
    if (!Number.isSafeInteger(limit) || limit < 1 || limit > 100)
      throw invalidRequest("Use a page limit from 1 to 100.");
    const query = new URLSearchParams({ limit: String(limit) });
    if (options.cursor !== undefined) {
      identifier(options.cursor, cursorPattern);
      query.set("cursor", options.cursor);
    }
    return this.request(
      "GET",
      `/cases/${acrId}/events?${query}`,
      downstreamPage,
      undefined,
      (value) => Array.isArray(value.events) && value.events.length <= limit,
    );
  }

  assign(
    acrId: string,
    assignee: string,
    options: { expectedGeneration: number; requestKey: string; recovery?: boolean },
  ): Promise<JsonRecord> {
    identifier(acrId);
    const { expectedGeneration, requestKey } = options;
    return this.request(
      "POST",
      `/cases/${acrId}/assignment`,
      caseSnapshot,
      {
        assignee,
        expected_generation: expectedGeneration,
        request_key: requestKey,
      },
      (value) =>
        value.acr_id === acrId &&
        value.generation === expectedGeneration &&
        isRecord(value.assignment) &&
        value.assignment.assignee === assignee,
      options.recovery,
    );
  }
}
