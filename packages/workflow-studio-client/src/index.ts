export type * from "./types.js";
import type {
  CatalogItem,
  ConnectorPack,
  ConnectorRegistration,
  Draft,
  EvidenceTrace,
  Operation,
  OperationRecord,
  RunSummary,
  TraceEvidenceOptions,
  ValidationReport,
  WatchRunOptions,
  DecisionRequest,
  ReviewRecord,
  ImportPreview,
  JsonValue,
  LogicAcknowledgement,
  LogicDraft,
  LogicFrozen,
  LogicPublishRequest,
  LogicSaveRequest,
  LogicSummary,
  LogicTestRequest,
  LogicTestResult,
  LogicUsage,
  Release,
  ReleaseGovernance,
  RequestStatus,
  Run,
  Receipt,
  Workflow,
  WorkflowBundle,
} from "./types.js";

export { StudioObservationAborted, StudioRequestError } from "./errors.js";
export type { RequestOutcome } from "./errors.js";
export { StudioWaitTimeout } from "./observation.js";
export { createApplicationTransport, createLoopbackTransport } from "./transport.js";
export type {
  ApplicationTransportOptions,
  LoopbackTransport,
  LoopbackTransportOptions,
  Transport,
  TransportOptions,
  TransportResponse,
} from "./transport.js";

import {
  canonicalJson,
  compactWireJson,
  parseWireJson,
  sha256,
  wireFloat,
} from "./canonical.js";
import { modelReceipt } from "./dependency-contract.js";
import {
  invalidRequest,
  markRecovery,
  responseError,
  StudioRequestError,
} from "./errors.js";
import {
  observe,
  settled,
  StudioWaitTimeout,
  watchSnapshots,
} from "./observation.js";
import { createApplicationTransport } from "./transport.js";
import { callerRequest, isApplicationPath } from "./application-paths.js";
import type { ApplicationTransportOptions, Transport } from "./transport.js";
import { walkEvidence } from "./trace.js";
import { jsonData, reviewTime, runStatus } from "./wire.js";
import {
  checkReleaseContract,
  matches,
  parseReleaseJson,
  parseReleaseDocument,
  releaseIdPattern,
  maxExtendedReleaseBytes,
  fitsReservedType,
  namesCertifiedType,
  hasBundleCases,
  validateCertifiedBundle,
  validateExtendedBundle,
  validateWorkflowPins,
} from "./release-contract.js";
import type { ReleaseContract } from "./release-contract.js";
import {
  acknowledgement,
  logicDraft,
  logicReceipt,
  logicRevisionRequest,
  logicSummaries,
  logicTestResult,
  logicUsage,
  logicVersion,
  logicVersions,
  validateSaveRequest,
} from "./logic-client-wire.js";

import { checkEventPage, iterateEventPages, runEventsPath } from "./events.js";
import type {
  RunEventOptions,
  RunEventPage,
  RunEventPageOptions,
} from "./events.js";
import { instrument } from "./instrumentation.js";
import type {
  ClientOptions,
  StudioInstrumentation,
} from "./instrumentation.js";
export { createOpenTelemetryInstrumentation } from "./instrumentation.js";
export type {
  ClientOptions,
  StudioInstrumentation,
  StudioInstrumentationEvent,
  StudioOperation,
  StudioTracer,
} from "./instrumentation.js";
export type {
  RunEvent,
  RunEventOptions,
  RunEventPage,
  RunEventPageOptions,
} from "./events.js";
export {
  createSimulationTransport,
  simulationResponse,
  simulateEventDelivery,
} from "./simulation.js";
export type {
  EventDeliveryFault,
  SimulationFault,
  SimulationStats,
  SimulationStep,
  WorkflowSimulation,
} from "./simulation.js";
export {
  compareReleases,
  validateReleaseLock,
} from "./release-compatibility.js";
export type {
  ReleaseCompatibilityChange,
  ReleaseCompatibilityReport,
  ReleaseCompatibilityStatus,
  ReleaseLockOptions,
} from "./release-compatibility.js";
export {
  guidelineOutputFields,
  parseReleaseContract,
  parseWorkflowBundle,
} from "./release-contract.js";
export {
  validateLogicDefinition,
  validateFrozenLogic,
} from "./logic-contract.js";
export type {
  LogicManifestDigest,
  ReleaseContract,
  ReleaseManifest,
} from "./release-contract.js";
export { bindWorkflow } from "./bound-workflow.js";
export { bindPricingWorkflow, PricingWorkflow } from "./pricing-workflow.js";
export type { PricingRequestHandle } from "./pricing-workflow.js";
export type {
  PricingFinding,
  PricingInputs,
  PricingKeyStatus,
  PricingRequestStatus,
  PricingResult,
  PricingRunStatus,
} from "./pricing-wire.js";
export type { ReleaseEligibility } from "./release-binding.js";
export type {
  BoundWorkflow,
  WorkflowOutcome,
  WorkflowRunHandle,
  WorkflowTraceOptions,
} from "./bound-workflow.js";

const mib = 1024 * 1024;
// A standby answers writes with 503 not_writer and a retry time (06-SPECS 2.2 item 6).
const standbyAttempts = 30;

function parseCallerResponse(source: string): unknown {
  return parseReleaseJson(source, 65536);
}

function logicRequest<T>(value: T, limit: number): T {
  try {
    jsonData(value, 0, 64);
    return parseReleaseJson(compactWireJson(value), limit, 64) as T;
  } catch {
    throw invalidRequest("Invalid or oversized Studio logic request.");
  }
}

function parseLogicRead(source: string): unknown {
  return parseReleaseJson(source, maxExtendedReleaseBytes, 64);
}

function validateLogicWorkflow(spec: Workflow): Promise<void> {
  return validateWorkflowPins(spec).catch(() => {
    throw invalidRequest("Invalid Studio workflow pins.");
  });
}

// A person: a local demo name or a hosted sign-in's canonical object ID.
const actorPattern =
  /^(?:[a-z][a-z0-9_.-]{0,63}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/;

function id(value: string, pattern = /^[a-z][a-z0-9_.-]{0,63}$/): string {
  if (!matches(value, pattern))
    throw new StudioRequestError("Invalid Studio identifier.");
  return value;
}
function safeField(value: unknown): value is string {
  return (
    typeof value === "string" &&
    /^[a-z][a-z0-9_]{0,63}$/.test(value) &&
    value !== "constructor" &&
    value !== "prototype"
  );
}

function diagnosticLocations(encoded?: string): {
  fields: Set<string>;
  nodes: Set<string>;
} {
  const fields = new Set<string>();
  const nodes = new Set<string>();
  if (encoded === undefined) return { fields, nodes };
  const sent = JSON.parse(encoded) as Record<string, unknown> | null;
  if (!sent || typeof sent !== "object") return { fields, nodes };
  for (const key of Object.keys(sent)) if (safeField(key)) fields.add(key);
  const spec = (sent.spec ?? sent) as Record<string, unknown>;
  const inputs = sent.inputs ?? spec.inputs;
  if (Array.isArray(inputs)) {
    for (const item of inputs) if (safeField(item?.name)) fields.add(item.name);
  } else if (inputs && typeof inputs === "object") {
    for (const key of Object.keys(inputs)) if (safeField(key)) fields.add(key);
  }
  if (Array.isArray(spec.nodes)) {
    for (const node of spec.nodes)
      if (
        typeof node?.id === "string" &&
        /^[a-z][a-z0-9_.-]{0,63}$/.test(node.id)
      )
        nodes.add(node.id);
  }
  return { fields, nodes };
}

function record(value: unknown, fields?: string[]): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new StudioRequestError("Invalid Studio response shape.");
  if (fields && Object.keys(value).some((key) => !fields.includes(key)))
    throw new StudioRequestError("Unexpected Studio response field.");
  return value as Record<string, unknown>;
}
function text(value: unknown): asserts value is string {
  if (typeof value !== "string")
    throw new StudioRequestError("Invalid Studio response shape.");
}
function identity(
  value: Record<string, unknown>,
  key: string,
  expected: string,
) {
  if (value[key] !== expected)
    throw new StudioRequestError(
      "The Studio response did not match the requested item.",
    );
}
function revision(value: unknown) {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 1)
    throw new StudioRequestError("Invalid Studio revision.");
}
function comparable(value: unknown): string {
  return canonicalJson(value, false);
}
function requestId(value: string, pattern?: RegExp): string {
  try {
    return id(value, pattern);
  } catch {
    throw invalidRequest("Invalid Studio identifier.");
  }
}

function digest(value: unknown) {
  text(value);
  if (!/^[a-f0-9]{64}$/.test(value))
    throw new StudioRequestError("Invalid Studio digest.");
}
function operationRecord(value: unknown): OperationRecord {
  const item = record(value);
  const operation = record(item.operation);
  text(operation.id);
  id(operation.id);
  text(operation.label);
  text(operation.description);
  text(operation.connection);
  if (
    !Array.isArray(operation.inputs) ||
    !Array.isArray(operation.outputs) ||
    (item.status !== "draft" && item.status !== "approved")
  )
    throw new StudioRequestError("Invalid Studio operation response.");
  record(operation.example_input);
  record(operation.fixture_response);
  return item as unknown as OperationRecord;
}

function validationReport(value: unknown): ValidationReport {
  const report = record(value);
  if (
    typeof report.valid !== "boolean" ||
    !Array.isArray(report.issues) ||
    report.valid !== (report.issues.length === 0)
  )
    throw new StudioRequestError("Invalid Studio validation response.");
  for (const item of report.issues) {
    const issue = record(item, ["code", "message", "node_id", "field"]);
    text(issue.code);
    text(issue.message);
    if (issue.node_id !== null) text(issue.node_id);
    if (issue.field !== null) text(issue.field);
  }
  return report as unknown as ValidationReport;
}

async function readResponse<T>(read: () => Promise<T>, requestKey?: string): Promise<T> {
  try {
    return await read();
  } catch (error) {
    if (error instanceof StudioRequestError) {
      if (error.outcome === "unknown") error.outcome = "read_only";
      if (requestKey !== undefined) error.requestKey = requestKey;
    }
    throw error;
  }
}

async function writeResponse<T>(write: () => Promise<T>, recoveryKey?: string): Promise<T> {
  try {
    return await write();
  } catch (error) {
    if (error instanceof StudioRequestError) {
      if (error.outcome === "read_only") error.outcome = "unknown";
      if (recoveryKey !== undefined) {
        error.requestKey = recoveryKey;
        markRecovery(error, true);
      }
    }
    throw error;
  }
}

function requestStatus(value: unknown): RequestStatus {
  const { state } = record(value);
  if (state === "unrecorded" || state === "abandoned") {
    record(value, ["state"]);
    return { state };
  }
  const { run_id, status } = record(value, ["state", "run_id", "status"]);
  if (state !== "accepted" || !runStatus(status))
    throw new StudioRequestError("Invalid Studio request status.");
  text(run_id);
  id(run_id, /^run_[a-f0-9]{24}$/);
  return { state, run_id, status };
}

function runRecord(value: Record<string, unknown>): Run {
  record(value, [
    "id",
    "workflow_name",
    "release_id",
    "release_digest",
    "version",
    "status",
    "inputs",
    "steps",
    "receipts",
    "result",
    "reason",
    "created_at",
    "finished_at",
    "execution",
    "approval",
  ]);
  text(value.id);
  id(value.id, /^run_[a-f0-9]{24}$/);
  text(value.release_id);
  id(value.release_id, /^rel_[a-f0-9]{24}$/);
  text(value.workflow_name);
  text(value.created_at);
  digest(value.release_digest);
  record(value.inputs);
  revision(value.version);
  const { status } = value;
  if (!runStatus(status) || !Array.isArray(value.steps))
    throw new StudioRequestError("Invalid Studio run response.");
  if (
    status === "running" ||
    status === "queued" ||
    status === "recovering" ||
    status === "awaiting_review"
      ? value.finished_at !== null
      : typeof value.finished_at !== "string"
  )
    throw new StudioRequestError("Invalid Studio run completion time.");
  for (const item of value.steps) {
    const step = record(item, [
      "sequence",
      "node_id",
      "label",
      "status",
      "time",
      "invocation_id",
      "receipt_id",
      "outcome",
      "recommended_route",
      "code",
    ]);
    revision(step.sequence);
    text(step.node_id);
    text(step.label);
    text(step.time);
    if (
      step.status !== "started" &&
      step.status !== "completed" &&
      step.status !== "blocked"
    )
      throw new StudioRequestError("Invalid Studio step state.");
    for (const key of ["invocation_id", "receipt_id", "outcome", "recommended_route", "code"])
      if (step[key] !== undefined) text(step[key]);
  }
  const receipts = record(value.receipts);
  for (const ref of Object.values(receipts)) {
    text(ref);
    id(ref, /^rcp_[a-f0-9]{24}$/);
  }
  if (status === "completed") {
    const result = record(value.result, [
        "fields",
        "origins",
        "receipt_id",
        "review",
      ]),
      fields = record(result.fields),
      origins = record(result.origins);
    text(result.receipt_id);
    if (
      (result.review !== "pending" && result.review !== "approved") ||
      !Object.values(receipts).includes(result.receipt_id) ||
      Object.values(origins).some((origin) => typeof origin !== "string") ||
      JSON.stringify(Object.keys(fields).sort()) !==
        JSON.stringify(Object.keys(origins).sort())
    )
      throw new StudioRequestError("Invalid Studio result response.");
  } else if (value.result !== null)
    throw new StudioRequestError("Invalid Studio result response.");
  if (status === "blocked") {
    const reason = record(value.reason, ["code", "message"]);
    text(reason.code);
    text(reason.message);
  } else if (value.reason !== null)
    throw new StudioRequestError("Invalid Studio failure state.");
  if ((status === "queued" || status === "recovering") && !value.execution)
    throw new StudioRequestError("Missing durable execution details.");
  if (value.execution !== undefined) {
    const execution = record(value.execution, [
      "mode",
      "attempt",
      "max_attempts",
      "next_node",
      "step_attempts",
      "events",
    ]);
    if (
      execution.mode !== "durable" ||
      (execution.max_attempts !== 3 && execution.max_attempts !== 6) ||
      !Number.isInteger(execution.attempt) ||
      Number(execution.attempt) < 0 ||
      Number(execution.attempt) > Number(execution.max_attempts) ||
      (status === "queued" &&
        execution.attempt !== 0 &&
        !(
          value.approval &&
          (record(value.approval).status === "approved" ||
            record(value.approval).status === "rejected")
        ))
    )
      throw new StudioRequestError("Invalid durable execution details.");
    if (execution.next_node !== null) text(execution.next_node);
    const attempts = record(execution.step_attempts);
    for (const count of Object.values(attempts)) {
      revision(count);
      if (Number(count) > 3)
        throw new StudioRequestError("Invalid retry count.");
    }
    if (!Array.isArray(execution.events) || execution.events.length > 100)
      throw new StudioRequestError("Invalid execution events.");
    execution.events.forEach((item, index) => {
      const event = record(item, ["sequence", "code", "time"]);
      if (
        event.sequence !== index + 1 ||
        typeof event.code !== "string" ||
        ![
          "submitted",
          "worker_started",
          "recovery_queued",
          "retry_scheduled",
          "completed",
          "blocked",
          "review_waiting",
          "review_decided",
          "review_rejected",
        ].includes(event.code)
      )
        throw new StudioRequestError("Invalid execution event.");
      text(event.time);
    });
  }
  if (value.approval !== undefined) {
    const approval = record(value.approval, [
      "review_id",
      "packet_digest",
      "status",
    ]);
    text(approval.review_id);
    id(approval.review_id, /^rev_[a-f0-9]{24}$/);
    digest(approval.packet_digest);
    if (
      typeof approval.status !== "string" ||
      !["pending", "approved", "rejected", "expired"].includes(approval.status)
    )
      throw new StudioRequestError("Invalid approval state.");
  }
  if (
    (status === "awaiting_review" &&
      (!value.execution ||
        !value.approval ||
        record(value.approval).status !== "pending")) ||
    (status === "rejected" &&
      (!value.approval ||
        record(value.approval).status !== "rejected" ||
        !value.execution)) ||
    (value.result &&
      record(value.result).review === "approved" &&
      (!value.approval || record(value.approval).status !== "approved")) ||
    (value.result &&
      value.approval &&
      (record(value.result).review !== "approved" ||
        record(value.approval).status !== "approved"))
  )
    throw new StudioRequestError("Invalid approval binding.");
  return value as unknown as Run;
}

async function reviewRecord(value: unknown): Promise<ReviewRecord> {
  const r = record(value, ["packet", "packet_digest", "status", "decision"]);
  const p = record(r.packet, [
    "schema_version",
    "id",
    "run_id",
    "workflow_id",
    "release_id",
    "release_digest",
    "node_id",
    "submitter",
    "fields",
    "origins",
    "receipt_digests",
    "created_at",
    "expires_at",
    "evidence_max_age_seconds",
  ]);
  for (const key of [
    "id",
    "run_id",
    "workflow_id",
    "release_id",
    "node_id",
    "submitter",
    "created_at",
    "expires_at",
  ])
    text(p[key]);
  id(p.id as string, /^rev_[a-f0-9]{24}$/);
  id(p.run_id as string, /^run_[a-f0-9]{24}$/);
  id(p.release_id as string, /^rel_[a-f0-9]{24}$/);
  for (const key of ["workflow_id", "node_id"]) id(p[key] as string);
  id(p.submitter as string, actorPattern);
  const created = reviewTime(p.created_at as string);
  const expires = reviewTime(p.expires_at as string);
  if (
    created === undefined ||
    expires === undefined ||
    expires - created < 60000000n ||
    expires - created > 86400000000n
  )
    throw new StudioRequestError("Invalid review lifetime.");
  digest(p.release_digest);
  digest(r.packet_digest);
  const fields = record(p.fields),
    origins = record(p.origins);
  if (
    p.schema_version !== 1 ||
    wireFloat(p, "schema_version") ||
    new TextEncoder().encode(canonicalJson(fields)).length > 16000 ||
    comparable(Object.keys(fields).sort()) !==
      comparable(Object.keys(origins).sort()) ||
    Object.values(origins).some((v) => typeof v !== "string") ||
    !Number.isInteger(p.evidence_max_age_seconds) ||
    wireFloat(p, "evidence_max_age_seconds") ||
    Number(p.evidence_max_age_seconds) < 60 ||
    Number(p.evidence_max_age_seconds) > 86400
  )
    throw new StudioRequestError("Invalid review packet.");
  for (const [key, value] of Object.entries(record(p.receipt_digests))) {
    id(key, /^rcp_[a-f0-9]{24}$/);
    digest(value);
  }
  if (
    typeof r.status !== "string" ||
    !["pending", "approved", "rejected", "expired"].includes(r.status)
  )
    throw new StudioRequestError("Invalid review state.");
  if (r.decision !== null) {
    const d = record(r.decision, [
      "id",
      "reviewer",
      "role",
      "decided_at",
      "packet_digest",
      "decision",
      "reason",
      "idempotency_key",
    ]);
    for (const key of [
      "id",
      "reviewer",
      "decided_at",
      "reason",
      "idempotency_key",
    ])
      text(d[key]);
    id(d.id as string, /^dec_[a-f0-9]{24}$/);
    id(d.reviewer as string, actorPattern);
    id(d.idempotency_key as string, /^[A-Za-z0-9_-]{8,80}$/);
    const decided = reviewTime(d.decided_at as string);
    if (
      !(d.reason as string).trim() ||
      [...(d.reason as string)].length > 500 ||
      decided === undefined ||
      decided < created ||
      decided >= expires ||
      d.packet_digest !== r.packet_digest ||
      d.role !== "reviewer" ||
      d.reviewer === p.submitter ||
      (d.decision !== "approve" && d.decision !== "reject") ||
      r.status !== (d.decision === "approve" ? "approved" : "rejected")
    )
      throw new StudioRequestError("Invalid decision binding.");
  } else if (["approved", "rejected"].includes(String(r.status)))
    throw new StudioRequestError("Missing decision record.");
  if ((await sha256(p)) !== r.packet_digest)
    throw new StudioRequestError(
      "Studio review packet digest mismatch.",
      undefined,
      undefined,
      "packet_digest_mismatch",
    );
  return r as unknown as ReviewRecord;
}

export class Client {
  private csrf = "";
  private applicationIdentity = false;
  private closed = false;
  private updatingSession = false;
  private sessionGeneration = 0;
  private readonly instrumentation?: StudioInstrumentation;
  constructor(
    private transport: Transport & { close?(): void },
    { instrumentation }: ClientOptions = {},
  ) {
    this.instrumentation = instrumentation;
  }

  static application(
    origin: string,
    options: ApplicationTransportOptions & ClientOptions,
  ): Client {
    const client = new Client(createApplicationTransport(origin, options), options);
    client.applicationIdentity = true;
    return client;
  }

  get usesApplicationIdentity(): boolean {
    return this.applicationIdentity;
  }

  async [callerRequest](
    path: string,
    method: "GET" | "POST" = "GET",
    body?: unknown,
  ): Promise<unknown> {
    if (!isApplicationPath(path, method))
      throw invalidRequest("Invalid Studio caller path.");
    return this.call(path.slice("/api".length), method, body, undefined, parseCallerResponse);
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.csrf = "";
    try {
      this.transport.close?.();
    } catch {
      throw new StudioRequestError(
        "Studio transport could not close.",
        undefined,
        undefined,
        "transport_error",
        "not_sent",
      );
    }
  }
  /** Internal namespace transport used by FinanceClient; no automatic retry. */
  async financeRequest(
    method: string,
    path: string,
    body?: unknown,
    { recovery }: { recovery?: boolean } = {},
  ): Promise<unknown> {
    if (
      !/^(GET|POST|PUT)$/.test(method) ||
      !/^\/(policy|cases|runs)(?:[/?]|$)/.test(path) ||
      path.includes("..")
    )
      throw invalidRequest("Invalid Finance request.");
    try {
      return await this.call("/finance" + path, method, body);
    } catch (error) {
      if (error instanceof StudioRequestError) markRecovery(error, recovery);
      throw error;
    }
  }
  /** Send once; while a standby answers not_writer, wait its retry time and repeat. A
   * standby refuses before anything changes, and a request key or the version a change was
   * based on keeps a repeat from landing twice. */
  private async call(
    path: string,
    method = "GET",
    body?: unknown,
    signal?: AbortSignal,
    parse: (body: string) => unknown = parseWireJson,
  ): Promise<unknown> {
    for (let attempt = 1; ; attempt++) {
      try {
        return await this.callOnce(path, method, body, signal, parse);
      } catch (error) {
        const wait =
          error instanceof StudioRequestError ? error.retryAfterSeconds : undefined;
        if (wait === undefined || attempt >= standbyAttempts || signal?.aborted || this.closed)
          throw error;
        await new Promise((resolve) => setTimeout(resolve, wait * 1000));
      }
    }
  }

  private async callOnce(
    path: string,
    method = "GET",
    body?: unknown,
    signal?: AbortSignal,
    parse: (body: string) => unknown = parseWireJson,
  ): Promise<unknown> {
    if (this.closed) throw invalidRequest("The Studio client is closed.");
    if (
      this.updatingSession &&
      path !== "/session" &&
      path !== "/session/identity"
    )
      throw invalidRequest("Wait for the Studio session update to finish.");
    const logic = path.startsWith("/logic/");
    const logicTest = logic && method === "POST" && path.endsWith("/test");
    const logicSave =
      logic && method === "PUT" && path.startsWith("/logic/definitions/");
    const logicArtifact =
      path.startsWith("/logic/workflows/") ||
      path.startsWith("/logic/import") ||
      path === "/logic/validate";
    const extendedResponse =
      logic ||
      (path.startsWith("/releases/") && path.endsWith("/contract")) ||
      path === "/workflows" ||
      path.startsWith("/workflows?") ||
      (path.startsWith("/workflows/") && path.endsWith("/bundle"));
    const requestLimit = logicTest
      ? 2 * mib
      : logicSave
        ? 512 * 1024
        : logicArtifact
          ? 16 * mib
          : 65536;
    const readOnly =
      method === "GET" ||
      path === "/validate" ||
      path === "/imports/preview" ||
      path === "/logic/validate" ||
      path === "/logic/import/preview" ||
      logicTest;
    let encoded: string | undefined;
    try {
      if (body !== undefined) {
        jsonData(body, 0, logic ? 64 : 24);
        encoded =
          logic ||
          (method === "POST" && (path === "/submissions" || path === "/runs"))
            ? compactWireJson(body)
            : JSON.stringify(body);
        if (new TextEncoder().encode(encoded).length > requestLimit)
          throw invalidRequest("Studio request is too large.");
      }
    } catch {
      throw invalidRequest("Invalid or oversized Studio request.");
    }
    const outcome = readOnly ? "read_only" : "unknown";
    let response;
    let status;
    try {
      response = await this.transport(`/api${path}`, {
        method,
        redirect: "error",
        headers: {
          "Content-Type": "application/json",
          "x-studio-csrf": this.csrf,
        },
        ...(encoded === undefined ? {} : { body: encoded }),
        ...(signal === undefined ? {} : { signal }),
      });
      status = response?.status;
    } catch (error) {
      if (error instanceof StudioRequestError && error.outcome === "not_sent")
        throw invalidRequest("Studio request could not be sent.");
      throw new StudioRequestError(
        "Studio transport failed. Inspect history before retrying.",
        undefined,
        undefined,
        "transport_error",
        outcome,
      );
    }
    if (!Number.isInteger(status) || status < 100 || status > 599)
      throw new StudioRequestError(
        "Invalid Studio response status.",
        undefined,
        undefined,
        "invalid_response",
        outcome,
      );
    const callerFailure = (status < 200 || status >= 300) &&
      isApplicationPath("/api" + path, method);
    let value: unknown;
    try {
      if (response.text) {
        const source = await response.text();
        const parseResponse =
          parse === parseWireJson && extendedResponse
            ? logicTest
              ? (raw: string) => parseReleaseJson(raw, 2 * mib, 64)
              : parseLogicRead
            : parse;
        value = callerFailure ? parseCallerResponse(source) : parseResponse(source);
      } else value = await response.json();
      jsonData(value, 0, extendedResponse || parse === parseCallerResponse ? 64 : 24);
      if (
        logic &&
        canonicalJson(value).length >
          (logicTest ? 2 * mib : maxExtendedReleaseBytes)
      )
        throw new Error();
    } catch {
      value = undefined;
      if (status >= 200 && status < 300)
        throw new StudioRequestError(
          "Invalid Studio response shape.",
          status,
          undefined,
          "invalid_response",
          outcome,
        );
    }
    if (status < 200 || status >= 300) {
      const { fields, nodes } = diagnosticLocations(encoded);
      const error = responseError(status, value, readOnly, fields, nodes,
        callerFailure ? path : undefined);
      const retry =
        value && typeof value === "object" && !Array.isArray(value)
          ? (value as Record<string, unknown>).retry_after_seconds
          : undefined;
      if (
        error.code === "not_writer" &&
        Number.isInteger(retry) &&
        (retry as number) > 0 &&
        (retry as number) <= 60
      )
        error.retryAfterSeconds = retry as number;
      throw error;
    }
    if (this.closed)
      throw new StudioRequestError(
        "The Studio client is closed.",
        status,
        undefined,
        "transport_error",
        outcome,
      );
    return value;
  }

  private async updateSession(
    path: string,
    accessCode?: string,
  ): Promise<void> {
    if (this.updatingSession)
      throw invalidRequest("A Studio session update is already in progress.");
    this.updatingSession = true;
    this.sessionGeneration++;
    try {
      const session = record(
        await this.call(
          path,
          accessCode === undefined ? "GET" : "POST",
          accessCode === undefined ? undefined : { access_code: accessCode },
        ),
      );
      text(session.csrf);
      if (!/^[A-Za-z0-9_-]{1,256}$/.test(session.csrf))
        throw new StudioRequestError("Invalid Studio session response.");
      this.csrf = session.csrf;
    } finally {
      this.updatingSession = false;
    }
  }

  async signInFixture(accessCode: string): Promise<void> {
    if (typeof accessCode !== "string")
      throw invalidRequest("Invalid fixture access code.", "access_code");
    await this.updateSession("/session/identity", accessCode);
  }

  /** Preserve the public array API while validating each page before continuing. */
  private async collection<T>(
    path: "/reviews" | "/runs" | "/workflows",
    parse: (item: unknown) => T | Promise<T>,
  ): Promise<T[]> {
    return readResponse(async () => {
      const session = this.sessionGeneration;
      const seen = new Set<string>();
      const result: T[] = [];
      let cursor: string | null = null;
      do {
        const query = "?limit=50" + (cursor ? "&cursor=" + cursor : "");
        const value = await this.call(path + query);
        // Older servers may ignore the query and send the entire list on page one.
        const page: Record<string, unknown> =
          !cursor && Array.isArray(value)
            ? { items: value, next_cursor: null }
            : record(value, ["items", "next_cursor"]);
        const { items, next_cursor: next } = page;
        if (
          !Array.isArray(items) ||
          (!Array.isArray(value) && items.length > 50) ||
          (next !== null &&
            (!matches(next, /^[A-Za-z0-9_-]{1,512}$/) || seen.has(next)))
        )
          throw new StudioRequestError("Invalid Studio collection response.");
        for (const item of items) result.push(await parse(item));
        if (session !== this.sessionGeneration || this.closed)
          throw new StudioRequestError(
            "Studio session changed while reading the list.",
          );
        cursor = next;
        if (cursor) seen.add(cursor);
      } while (cursor);
      return result;
    });
  }

  async reviews(): Promise<ReviewRecord[]> {
    return this.collection("/reviews", reviewRecord);
  }
  async getReview(
    reviewId: string,
    signal?: AbortSignal,
  ): Promise<ReviewRecord> {
    requestId(reviewId, /^rev_[a-f0-9]{24}$/);
    return readResponse(async () => {
      const value = await reviewRecord(
        await this.call(`/reviews/${reviewId}`, "GET", undefined, signal),
      );
      identity(value.packet, "id", reviewId);
      return value;
    });
  }
  async decideReview(
    reviewId: string,
    request: DecisionRequest,
    { recovery }: { recovery?: boolean } = {},
  ): Promise<ReviewRecord> {
    requestId(reviewId, /^rev_[a-f0-9]{24}$/);
    try {
      jsonData(request);
      // Keep the dispatched action and key while awaiting transport.
      request = { ...request };
      record(request, [
        "packet_digest",
        "decision",
        "reason",
        "idempotency_key",
      ]);
      digest(request.packet_digest);
      text(request.reason);
      if (
        !request.reason.trim() ||
        [...request.reason].length > 500 ||
        (request.decision !== "approve" && request.decision !== "reject")
      )
        throw new Error();
      requestId(request.idempotency_key, /^[A-Za-z0-9_-]{8,80}$/);
    } catch {
      throw invalidRequest("Invalid review decision request.");
    }
    try {
      const value = await reviewRecord(
        await this.call(`/reviews/${reviewId}/decisions`, "POST", request),
      );
      identity(
        value.packet as unknown as Record<string, unknown>,
        "id",
        reviewId,
      );
      if (
        !value.decision ||
        Object.entries(request).some(
          ([key, item]) =>
            (value.decision as unknown as Record<string, unknown>)[key] !==
            item,
        )
      )
        throw new StudioRequestError("Mismatched review decision.");
      return value;
    } catch (error) {
      if (error instanceof StudioRequestError) {
        error.requestKey = request.idempotency_key;
        markRecovery(error, recovery);
      }
      throw error;
    }
  }
  async connect(): Promise<void> {
    await this.updateSession("/session");
  }
  async catalog(): Promise<CatalogItem[]> {
    return readResponse(async () => {
      const items = await this.call("/catalog");
      if (!Array.isArray(items))
        throw new StudioRequestError("Invalid Studio catalog response.");
      return items.map((value) => {
        operationRecord(value);
        const item = record(value);
        record(item.request_schema);
        record(item.response_schema);
        text(item.endpoint);
        if (
          item.endpoint !==
          `POST /synthetic/operations/${record(item.operation).id}`
        )
          throw new StudioRequestError("Invalid Studio catalog endpoint.");
        return item as unknown as CatalogItem;
      });
    });
  }

  async register(operation: Operation): Promise<OperationRecord> {
    const operationId = requestId(operation?.id);
    const result = operationRecord(
      await this.call("/operations", "POST", operation),
    );
    identity(result.operation, "id", operationId);
    identity(result, "status", "draft");
    return result;
  }

  async registerConnector(pack: ConnectorPack): Promise<ConnectorRegistration> {
    const connectorId = requestId(pack?.id);
    const version = requestId(pack.version, /^[0-9]+\.[0-9]+\.[0-9]+$/);
    if (
      !Array.isArray(pack.operations) ||
      pack.operations.length < 1 ||
      pack.operations.length > 20
    )
      throw invalidRequest(
        "Invalid Studio connector operations.",
        "operations",
      );
    const operations = pack.operations.map((operation) =>
      requestId(operation?.id),
    );
    const result = record(await this.call("/connectors", "POST", pack));
    identity(result, "id", connectorId);
    identity(result, "version", version);
    identity(result, "status", "draft");
    if (
      !Array.isArray(result.operations) ||
      comparable(result.operations) !== comparable(operations)
    )
      throw new StudioRequestError("Invalid Studio connector response.");
    return result as unknown as ConnectorRegistration;
  }

  async logicDefinitions(): Promise<LogicSummary[]> {
    return readResponse(async () =>
      logicSummaries(await this.call("/logic/definitions")),
    );
  }

  async getLogicDefinition(logicId: string): Promise<LogicDraft> {
    requestId(logicId);
    return readResponse(async () =>
      logicDraft(await this.call(`/logic/definitions/${logicId}`), logicId),
    );
  }

  async saveLogicDefinition(
    logicId: string,
    request: LogicSaveRequest,
  ): Promise<LogicDraft> {
    requestId(logicId);
    request = logicRequest(request, 512 * 1024);
    try {
      validateSaveRequest(request);
      if (request.definition.id !== logicId) throw new Error();
    } catch {
      throw invalidRequest("Invalid Studio logic draft.");
    }
    const expectedDigest = await sha256(request.definition);
    return writeResponse(async () => {
      const draft = await logicDraft(
        await this.call(`/logic/definitions/${logicId}`, "PUT", request),
        logicId,
      );
      if (
        draft.revision !== request.revision + 1 ||
        draft.digest !== expectedDigest ||
        draft.workflow_id !== request.workflow_id ||
        draft.visibility !== request.visibility ||
        canonicalJson(draft.case_reasons) !==
          canonicalJson(request.case_reasons)
      )
        throw new StudioRequestError(
          "The saved logic draft did not match the request.",
        );
      return draft;
    });
  }

  async testLogicDefinition(
    logicId: string,
    request: LogicTestRequest,
  ): Promise<LogicTestResult> {
    requestId(logicId);
    request = logicRequest(request, 2 * mib);
    try {
      logicRevisionRequest(request, "test");
    } catch {
      throw invalidRequest("Invalid Studio logic test.");
    }
    return readResponse(async () =>
      logicTestResult(
        await this.call(`/logic/definitions/${logicId}/test`, "POST", request),
        request,
      ),
    );
  }

  async publishLogicDefinition(
    logicId: string,
    request: LogicPublishRequest,
  ): Promise<LogicFrozen> {
    requestId(logicId);
    request = logicRequest(request, 65536);
    try {
      logicRevisionRequest(request, "publish");
    } catch {
      throw invalidRequest("Invalid Studio logic publication.");
    }
    return writeResponse(async () =>
      logicVersion(
        await this.call(
          `/logic/definitions/${logicId}/publish`,
          "POST",
          request,
        ),
        logicId,
        undefined,
        request.digest,
      ),
    );
  }

  async logicVersions(logicId: string): Promise<LogicFrozen[]> {
    requestId(logicId);
    return readResponse(async () =>
      logicVersions(
        await this.call(`/logic/definitions/${logicId}/versions`),
        logicId,
      ),
    );
  }

  async getLogicVersion(
    logicId: string,
    version: number,
  ): Promise<LogicFrozen> {
    requestId(logicId);
    if (!Number.isSafeInteger(version) || version < 1)
      throw invalidRequest("Invalid Studio logic version.");
    return readResponse(async () =>
      logicVersion(
        await this.call(`/logic/definitions/${logicId}/versions/${version}`),
        logicId,
        version,
      ),
    );
  }

  async logicUsage(logicId: string): Promise<LogicUsage[]> {
    requestId(logicId);
    return readResponse(async () =>
      logicUsage(await this.call(`/logic/definitions/${logicId}/usage`)),
    );
  }

  async validate(spec: Workflow): Promise<ValidationReport> {
    let path = "/validate";
    if (spec?.schema_version === 4) {
      spec = logicRequest(spec, 16 * mib);
      await validateLogicWorkflow(spec);
      path = "/logic/validate";
    }
    return readResponse(async () =>
      validationReport(await this.call(path, "POST", spec)),
    );
  }

  async exportBundle(workflowId: string): Promise<WorkflowBundle> {
    requestId(workflowId);
    return readResponse(async () => {
      const result = record(
        await this.call(`/workflows/${workflowId}/bundle`),
        ["format", "version", "content", "digest"],
      );
      if (result.version === 2)
        return validateExtendedBundle(result, workflowId);
      // A bundle that names or carries a certified type is held to that type.
      if (namesCertifiedType(result) || hasBundleCases(result))
        return validateCertifiedBundle(result, workflowId);
      const content = record(result.content, [
        "workflow",
        "operations",
        "tests",
      ]);
      identity(record(content.workflow), "id", workflowId);
      digest(result.digest);
      if (
        result.format !== "workflow-studio.bundle" ||
        result.version !== 1 ||
        record(content.workflow).schema_version === 4 ||
        wireFloat(result, "version") ||
        !Array.isArray(content.operations) ||
        content.operations.length > 20 ||
        !Array.isArray(content.tests) ||
        content.tests.length > 12 ||
        canonicalJson(result).length > 65536 ||
        (await sha256(content)) !== result.digest
      )
        throw new StudioRequestError("Invalid Studio bundle response.");
      // A workflow with a reserved ID belongs to its type with no entry that says so.
      if (!fitsReservedType(result))
        throw new StudioRequestError("Invalid Studio bundle response.");
      return result as unknown as WorkflowBundle;
    });
  }

  async history(): Promise<RunSummary[]> {
    return this.collection("/runs", (value) => {
      const run = record(value);
      text(run.id);
      id(run.id, /^run_[a-f0-9]{24}$/);
      text(run.workflow_name);
      text(run.created_at);
      revision(run.version);
      if (!runStatus(run.status))
        throw new StudioRequestError("Invalid Studio run status.");
      if (run.status === "blocked") {
        const reason = record(run.reason, ["code", "message"]);
        text(reason.code);
        text(reason.message);
      } else if (run.reason !== null) {
        throw new StudioRequestError("Invalid Studio run reason.");
      }
      return run as unknown as RunSummary;
    });
  }

  async save(spec: Workflow, expectedRevision: number): Promise<Draft> {
    const workflowId = requestId(spec?.id);
    if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 0)
      throw invalidRequest("Invalid Studio revision.", "revision");
    const newFormat = spec.schema_version === 4;
    if (newFormat) {
      spec = logicRequest(spec, 16 * mib);
      await validateLogicWorkflow(spec);
    }
    const result = record(
      await this.call(
        `${newFormat ? "/logic" : ""}/workflows/${workflowId}`,
        "PUT",
        {
          spec,
          revision: expectedRevision,
        },
      ),
    );
    identity(record(result.spec), "id", workflowId);
    if (result.revision !== expectedRevision + 1)
      throw new StudioRequestError("Invalid Studio draft revision.");
    text(result.saved_at);
    if (newFormat) {
      if (record(result.spec).schema_version !== 4)
        throw new StudioRequestError("Invalid Studio workflow version.");
      await validateWorkflowPins(result.spec as Workflow);
    }
    return result as unknown as Draft;
  }
  async previewImport(document: string): Promise<ImportPreview> {
    // Preserve the legacy preview request and its server-side diagnostics.
    let candidate: unknown;
    try {
      candidate = parseLogicRead(document);
    } catch {
      candidate = undefined;
    }
    const v2 =
      candidate &&
      typeof candidate === "object" &&
      (candidate as WorkflowBundle).version === 2;
    if (v2) {
      try {
        await validateExtendedBundle(candidate);
      } catch {
        throw invalidRequest("Invalid Studio workflow bundle.");
      }
    }
    return readResponse(async () => {
      const result = record(
        await this.call(
          v2 ? "/logic/import/preview" : "/imports/preview",
          "POST",
          {
            document: v2 ? candidate : document,
          },
        ),
      );
      if (
        typeof result.valid !== "boolean" ||
        !Array.isArray(result.issues) ||
        !Array.isArray(result.operations) ||
        !Array.isArray(result.tests)
      )
        throw new StudioRequestError("Invalid Studio preview response.");
      record(result.workflow);
      if (v2) await validateWorkflowPins(result.workflow as Workflow);
      return result as unknown as ImportPreview;
    });
  }
  async workflows(): Promise<Draft[]> {
    return this.collection("/workflows", async (draft) => {
      const item = record(draft);
      const spec = record(item.spec);
      text(spec.id);
      id(spec.id);
      revision(item.revision);
      text(item.saved_at);
      if (spec.schema_version === 4)
        await validateWorkflowPins(item.spec as Workflow);
      return item as unknown as Draft;
    });
  }
  async approveFixture(operationId: string): Promise<OperationRecord> {
    requestId(operationId);
    const result = record(
      await this.call(`/operations/${operationId}/approve`, "POST", {}),
    );
    identity(record(result.operation), "id", operationId);
    if (result.status !== "approved")
      throw new StudioRequestError("Invalid Studio approval response.");
    return result as unknown as OperationRecord;
  }
  async importBundle(bundle: WorkflowBundle): Promise<Draft> {
    let workflowId: string;
    const v2 = bundle?.version === 2;
    try {
      if (v2) {
        bundle = logicRequest(bundle, maxExtendedReleaseBytes);
        await validateExtendedBundle(bundle);
      } else if (namesCertifiedType(bundle) || hasBundleCases(bundle)) {
        // A bundle that names or carries a certified type is checked before it is sent,
        // from a copy of its own, so what is sent is what was checked.
        bundle = logicRequest(bundle, maxExtendedReleaseBytes);
        await validateCertifiedBundle(bundle);
      } else {
        jsonData(bundle);
        if (bundle.content.workflow.schema_version === 4) throw new Error();
        // A workflow with a reserved ID belongs to its type with no entry that says so.
        if (!fitsReservedType(bundle)) throw new Error();
      }
      workflowId = requestId(bundle.content.workflow.id);
    } catch {
      throw invalidRequest("Invalid Studio workflow bundle.");
    }
    const result = record(
      v2
        ? await this.call("/logic/import", "POST", { document: bundle })
        : await this.call("/imports", "POST", {
            document: canonicalJson(bundle),
          }),
    );
    identity(record(result.spec), "id", workflowId);
    if (result.revision !== 1)
      throw new StudioRequestError("Invalid Studio draft revision.");
    text(result.saved_at);
    if (v2) await validateWorkflowPins(result.spec as Workflow);
    return result as unknown as Draft;
  }
  async logicImportComparisons(draft: Draft) {
    const path = `/logic/workflows/${requestId(draft.spec.id)}/qualify`;
    const data = record(await this.call(path, "GET"), [
      "revision",
      "comparisons",
    ]);
    if (
      data.revision !== draft.revision ||
      !Array.isArray(data.comparisons) ||
      data.comparisons.length > 20
    )
      throw new StudioRequestError(
        "Import comparisons did not match the saved draft.",
      );
    const comparisons = data.comparisons.map((entry: unknown) => {
      const change = record(entry, [
        "id",
        "version",
        "digest",
        "previous_version",
        "previous_digest",
        "cases",
      ]);
      const pin = draft.spec.logic_definitions?.[String(change.digest)];
      if (
        !pin ||
        pin.id !== change.id ||
        pin.version !== change.version ||
        !Number.isSafeInteger(change.previous_version) ||
        Number(change.previous_version) < 1 ||
        !Array.isArray(change.cases) ||
        change.cases.length > 100
      )
        throw new StudioRequestError(
          "Import comparisons did not match the pinned version.",
        );
      digest(change.previous_digest);
      const cases = change.cases.map((value: unknown) => {
        const item = record(value, ["id", "before", "after"]);
        text(item.id);
        return {
          id: item.id,
          before: record(item.before),
          after: item.after === null ? null : record(item.after),
        };
      });
      return {
        id: pin.id,
        version: pin.version,
        digest: pin.digest,
        previous_version: Number(change.previous_version),
        previous_digest: String(change.previous_digest),
        cases,
      };
    });
    return { revision: draft.revision, comparisons };
  }
  async qualifyLogicImport(
    draft: Draft,
    acknowledgements: Record<string, LogicAcknowledgement> = {},
    caseReasons?: Record<string, Record<string, string>>,
  ): Promise<LogicFrozen[]> {
    draft = logicRequest(draft, maxExtendedReleaseBytes);
    const workflowId = requestId(draft?.spec?.id);
    if (!Number.isSafeInteger(draft.revision) || draft.revision < 1)
      throw invalidRequest("Invalid Studio revision.", "revision");
    await validateLogicWorkflow(draft.spec);
    acknowledgements = logicRequest(acknowledgements, 65536);
    const pins = draft.spec.logic_definitions ?? {};
    if (caseReasons !== undefined) {
      caseReasons = logicRequest(caseReasons, 256 * 1024);
      if (
        canonicalJson(caseReasons).length > 256 * 1024 ||
        Object.entries(caseReasons).some(
          ([pin, reasons]) =>
            !Object.hasOwn(pins, pin) ||
            !reasons ||
            typeof reasons !== "object" ||
            Array.isArray(reasons) ||
            Object.keys(reasons).length > 100 ||
            Object.values(reasons).some(
              (reason) =>
                typeof reason !== "string" ||
                !reason.trim() ||
                Array.from(reason).length > 1000,
            ),
        )
      )
        throw invalidRequest("Invalid Studio import case reasons.");
    }
    try {
      for (const [pin, entry] of Object.entries(record(acknowledgements))) {
        if (!Object.hasOwn(pins, pin)) throw new Error();
        acknowledgement(entry, pin);
      }
    } catch {
      throw invalidRequest("Invalid Studio logic import acknowledgement.");
    }
    return writeResponse(async () => {
      const value = await this.call(
        `/logic/workflows/${workflowId}/qualify`,
        "POST",
        {
          revision: draft.revision,
          acknowledgements,
          ...(caseReasons === undefined ? {} : { case_reasons: caseReasons }),
        },
      );
      if (!Array.isArray(value) || value.length !== Object.keys(pins).length)
        throw new StudioRequestError(
          "Invalid Studio logic qualification response.",
        );
      const seen = new Set<string>();
      return Promise.all(
        value.map((item) => {
          const digest = record(item).digest;
          if (
            typeof digest !== "string" ||
            !Object.hasOwn(pins, digest) ||
            seen.has(digest)
          )
            throw new StudioRequestError(
              "Invalid Studio logic qualification pin.",
            );
          seen.add(digest);
          const pin = pins[digest];
          return logicVersion(item, pin.id, pin.version, digest);
        }),
      );
    });
  }

  async publish(
    workflowId: string,
    expectedRevision: number,
  ): Promise<Release> {
    requestId(workflowId);
    if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 1)
      throw invalidRequest("Invalid Studio revision.", "revision");
    const result = record(
      await this.call(`/workflows/${workflowId}/publish`, "POST", {
        revision: expectedRevision,
      }),
    );
    identity(result, "workflow_id", workflowId);
    text(result.id);
    id(result.id, /^rel_[a-f0-9]{24}$/);
    revision(result.version);
    digest(result.digest);
    text(result.created_at);
    return result as unknown as Release;
  }
  activate(releaseId: string): Promise<ReleaseGovernance> {
    return this.releaseTransition(releaseId, "activate", "active");
  }

  quarantine(releaseId: string): Promise<ReleaseGovernance> {
    return this.releaseTransition(releaseId, "quarantine", "quarantined");
  }

  restore(releaseId: string): Promise<ReleaseGovernance> {
    return this.releaseTransition(releaseId, "restore", "published");
  }

  private releaseTransition(
    releaseId: string,
    action: "activate" | "quarantine" | "restore",
    status: ReleaseGovernance["status"],
  ): Promise<ReleaseGovernance> {
    requestId(releaseId, releaseIdPattern);
    return writeResponse(async () => {
      const result = record(await this.call(`/releases/${releaseId}/${action}`, "POST", {}), [
        "status", "release_digest", "authors", "publisher", "published_at", "changed_by", "changed_at",
      ]);
      if (result.status !== status || !Array.isArray(result.authors))
        throw new StudioRequestError("Invalid Studio release governance response.");
      digest(result.release_digest);
      for (const author of result.authors) text(author);
      text(result.publisher);
      text(result.published_at);
      if (result.changed_by !== null) text(result.changed_by);
      if (result.changed_at !== null) text(result.changed_at);
      return result as unknown as ReleaseGovernance;
    });
  }

  async run(
    releaseId: string,
    inputs: Record<string, JsonValue>,
    requestKey: string,
    { recovery }: { recovery?: boolean } = {},
  ): Promise<Run> {
    return this.startRun(releaseId, inputs, requestKey, false, recovery);
  }
  async getReleaseContract(releaseId: string): Promise<ReleaseContract> {
    if (!matches(releaseId, releaseIdPattern))
      throw invalidRequest("Invalid Studio release identifier.");
    return readResponse(async () =>
      checkReleaseContract(
        await this.call(
          `/releases/${releaseId}/contract`,
          "GET",
          undefined,
          undefined,
          parseReleaseDocument,
        ),
        releaseId,
      ),
    );
  }

  async submitRun(
    releaseId: string,
    inputs: Record<string, JsonValue>,
    requestKey: string,
    { recovery }: { recovery?: boolean } = {},
  ): Promise<Run> {
    return this.startRun(releaseId, inputs, requestKey, true, recovery);
  }
  async getRequestStatus(key: string): Promise<RequestStatus> {
    requestId(key, /^[A-Za-z0-9_-]{8,80}$/);
    return readResponse(async () => {
      return requestStatus(await this.call(
        `/submissions/by-key/${key}`, "GET", undefined, undefined, parseCallerResponse,
      ));
    }, key);
  }

  async giveUpRequest(key: string): Promise<RequestStatus> {
    requestId(key, /^[A-Za-z0-9_-]{8,80}$/);
    return writeResponse(async () => {
      const result = requestStatus(await this.call(
        "/submissions/by-key/give-up", "POST", { key }, undefined, parseCallerResponse,
      ));
      if (result.state === "unrecorded")
        throw new StudioRequestError("Invalid Studio give-up response.");
      return result;
    }, key);
  }

  async waitForRun(
    runId: string,
    timeoutMs = 30000,
    intervalMs = 200,
  ): Promise<Run> {
    for await (const run of this.watchRun(runId, {
      timeoutMs,
      intervalMs,
      maxPolls: 30001,
    }))
      if (settled(run)) return run;
    throw new StudioWaitTimeout(runId);
  }

  async *watchRun(
    runId: string,
    options?: WatchRunOptions,
  ): AsyncGenerator<Run, void, void> {
    requestId(runId, /^run_[a-f0-9]{24}$/);
    yield* watchSnapshots(
      runId,
      (signal) => this.inspect(runId, signal),
      options,
    );
  }

  private async startRun(
    releaseId: string,
    inputs: Record<string, JsonValue>,
    requestKey: string,
    durable: boolean,
    recovery = false,
  ): Promise<Run> {
    requestId(releaseId, /^rel_[a-f0-9]{24}$/);
    requestId(requestKey, /^[A-Za-z0-9_-]{8,80}$/);
    try {
      jsonData(inputs);
      record(inputs);
    } catch {
      throw invalidRequest("Invalid Studio run inputs.", "inputs");
    }
    return instrument(
      this.instrumentation,
      "submit_run",
      { releaseId },
      async () => {
        try {
          const expectedInputs = comparable(inputs);
          const result = record(
            await this.call(durable ? "/submissions" : "/runs", "POST", {
              release_id: releaseId,
              inputs,
              idempotency_key: requestKey,
            }),
          );
          identity(result, "release_id", releaseId);
          const run = runRecord(result);
          if (comparable(run.inputs) !== expectedInputs)
            throw new StudioRequestError(
              "The Studio run response did not match the request inputs.",
            );
          return run;
        } catch (error) {
          const safe =
            error instanceof StudioRequestError
              ? error
              : new StudioRequestError("Invalid Studio run response.");
          safe.requestKey = requestKey;
          markRecovery(safe, recovery);
          throw safe;
        }
      },
      (run) => ({ runId: run.id, status: run.status }),
    );
  }

  async inspect(runId: string, signal?: AbortSignal): Promise<Run> {
    requestId(runId, /^run_[a-f0-9]{24}$/);
    return instrument(
      this.instrumentation,
      "get_run",
      { runId },
      () =>
        readResponse(async () => {
          const result = record(
            await this.call(`/runs/${runId}`, "GET", undefined, signal),
          );
          identity(result, "id", runId);
          return runRecord(result);
        }),
      (run) => ({ releaseId: run.release_id, status: run.status }),
    );
  }

  async getRun(runId: string): Promise<Run> {
    return this.inspect(runId);
  }

  async getRunEvents(
    runId: string,
    { cursor, limit = 100, signal }: RunEventOptions = {},
  ): Promise<RunEventPage> {
    const path = runEventsPath(runId, cursor, limit);
    return instrument(
      this.instrumentation,
      "get_run_events",
      { runId },
      () =>
        observe(runId, signal, () =>
          readResponse(async () =>
            checkEventPage(
              await this.call(path, "GET", undefined, signal, parseCallerResponse),
              runId,
              limit,
              cursor,
            ),
          ),
        ),
      (page) => ({
        releaseId: page.release_id,
        status: page.events.at(-1)?.status,
      }),
    );
  }

  eventPages(
    runId: string,
    options?: RunEventPageOptions,
  ): AsyncGenerator<RunEventPage, void, void> {
    return iterateEventPages(
      (pageOptions) => this.getRunEvents(runId, pageOptions),
      options,
    );
  }

  async getEvidence(runId: string, receiptId: string): Promise<Receipt> {
    return this.evidence(runId, receiptId);
  }

  async traceEvidence(
    runId: string,
    receiptId: string,
    { maxDepth = 8, maxReceipts = 64, signal }: TraceEvidenceOptions = {},
  ): Promise<EvidenceTrace> {
    requestId(runId, /^run_[a-f0-9]{24}$/);
    requestId(receiptId, /^rcp_[a-f0-9]{24}$/);
    if (
      !Number.isInteger(maxDepth) ||
      maxDepth < 0 ||
      maxDepth > 32 ||
      !Number.isInteger(maxReceipts) ||
      maxReceipts < 1 ||
      maxReceipts > 256
    )
      throw invalidRequest("Use a bounded evidence depth and receipt count.");
    return walkEvidence(receiptId, maxDepth, maxReceipts, (nextId) =>
      observe(runId, signal, () => this.evidence(runId, nextId, signal)),
    );
  }

  async evidence(
    runId: string,
    receiptId: string,
    signal?: AbortSignal,
  ): Promise<Receipt> {
    requestId(runId, /^run_[a-f0-9]{24}$/);
    requestId(receiptId, /^rcp_[a-f0-9]{24}$/);
    return instrument(
      this.instrumentation,
      "get_evidence",
      { runId },
      () =>
        readResponse(async () => {
          const result = record(
            await this.call(
              `/runs/${runId}/evidence/${receiptId}`,
              "GET",
              undefined,
              signal,
            ),
            [
              "id",
              "run_id",
              "node_id",
              "invocation_id",
              "operation_id",
              "release_digest",
              "request_digest",
              "content_digest",
              "origin",
              "payload",
              "lineage",
              "captured_at",
              "integrity",
              "logic",
              "model",
            ],
          );
          identity(result, "run_id", runId);
          identity(result, "id", receiptId);
          record(result.payload);
          for (const item of Object.values(record(result.lineage))) {
            const lineage = record(item, [
              "receipt_id",
              "source",
              "field",
              "path",
              "value_digest",
              "origin",
            ]);
            if (lineage.receipt_id !== null) {
              text(lineage.receipt_id);
              id(lineage.receipt_id, /^rcp_[a-f0-9]{24}$/);
            }
            text(lineage.source);
            text(lineage.field);
            text(lineage.origin);
            digest(lineage.value_digest);
            if (
              lineage.path !== undefined &&
              (!Array.isArray(lineage.path) ||
                lineage.path.some((part) => typeof part !== "string"))
            )
              throw new StudioRequestError("Invalid Studio lineage path.");
          }
          digest(result.content_digest);
          digest(result.request_digest);
          digest(result.release_digest);
          text(result.operation_id);
          if (Object.hasOwn(result, "logic")) {
            if (result.operation_id !== "logic")
              throw new StudioRequestError("Invalid Studio logic receipt.");
            logicReceipt(result.logic, result.payload);
          }
          if (Object.hasOwn(result, "model"))
            modelReceipt(result.model, result.origin, record(result.payload));
          text(result.node_id);
          text(result.invocation_id);
          text(result.origin);
          text(result.captured_at);
          if (result.integrity !== "verified")
            throw new StudioRequestError("Invalid Studio evidence state.");
          if ((await sha256(result.payload)) !== result.content_digest)
            throw new StudioRequestError(
              "Studio evidence digest mismatch.",
              undefined,
              undefined,
              "receipt_digest_mismatch",
              "read_only",
            );
          return result as unknown as Receipt;
        }),
      (receipt) => ({ stepId: receipt.node_id }),
    );
  }
}

export { FinanceClient } from "./finance.js";
