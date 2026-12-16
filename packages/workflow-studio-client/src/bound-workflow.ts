import { canonicalJson, compactWireJson, parseWireJson } from "./canonical.js";
import { approvedResult } from "./dependency-contract.js";
import { invalidRequest, StudioRequestError } from "./errors.js";
import type { Client } from "./index.js";
import { iterateEventPages } from "./events.js";
import type {
  RunEventOptions,
  RunEventPage,
  RunEventPageOptions,
} from "./events.js";
import {
  observe,
  settled,
  StudioWaitTimeout,
  watchSnapshots,
} from "./observation.js";
import {
  checkPayload,
  invalidRelease,
  matches,
  PayloadError,
} from "./release-contract.js";
import type { ReleaseContract } from "./release-contract.js";
import { releaseBinding } from "./release-binding.js";
import type { ReleaseEligibility } from "./release-binding.js";
import type {
  EvidenceTrace,
  JsonValue,
  Receipt,
  Run,
  TraceEvidenceOptions,
  WatchRunOptions,
} from "./types.js";
import { jsonData } from "./wire.js";
import { logicFieldList } from "./schema-wire.js";

type Fields = Record<string, JsonValue>;
export type WorkflowTraceOptions = TraceEvidenceOptions & {
  receiptId?: string;
};
type CompletedRun = Run & {
  status: "completed";
  result: NonNullable<Run["result"]>;
};

export type WorkflowOutcome<Outputs> =
  | {
      state: "completed";
      run: CompletedRun;
      fields: Outputs;
      approved: boolean;
    }
  | {
      state: "awaiting_review";
      run: Run & { status: "awaiting_review" };
      approved: false;
    }
  | { state: "blocked"; run: Run & { status: "blocked" }; approved: false }
  | { state: "rejected"; run: Run & { status: "rejected" }; approved: false };

export type WorkflowRunHandle<Outputs> = {
  readonly id: string;
  inspect(signal?: AbortSignal): Promise<Run>;
  observe(options?: WatchRunOptions): Promise<WorkflowOutcome<Outputs>>;
  getEvents(options?: RunEventOptions): Promise<RunEventPage>;
  eventPages(
    options?: RunEventPageOptions,
  ): AsyncGenerator<RunEventPage, void, void>;
  trace(options?: WorkflowTraceOptions): Promise<EvidenceTrace>;
};

import type { RequestStatus } from "./types.js";

export type BoundWorkflow<Inputs, Outputs> = {
  validateInputs(inputs: unknown): Inputs;
  checkRelease(): Promise<ReleaseEligibility>;
  submit(
    inputs: Inputs,
    options: { requestKey: string; recovery?: boolean },
  ): Promise<WorkflowRunHandle<Outputs>>;
  getRequestStatus(requestKey: string): Promise<RequestStatus>;
  giveUpRequest(requestKey: string): Promise<RequestStatus>;
  reopen(runId: string): WorkflowRunHandle<Outputs>;
};

const runIdPattern = /^run_[a-f0-9]{24}$/;
const requestKeyPattern = /^[A-Za-z0-9_-]{8,80}$/;

export function bindWorkflow<
  Inputs extends object = Fields,
  Outputs extends object = Fields,
>(
  client: Client,
  source: string | ReleaseContract,
): BoundWorkflow<Inputs, Outputs> {
  const { release, shape, verify, verifyForWrite, checkRelease } = releaseBinding(client, source);
  const pin = release.material.spec.certified_type;
  if (pin?.id === "pricing-review" && pin.version !== 1)
    throw invalidRelease("Use a supported pricing request client for this release.");

  function validateInputs(inputs: unknown): Inputs {
    try {
      jsonData(inputs);
      const snapshot = parseWireJson(compactWireJson(inputs));
      checkPayload(release.material.spec.inputs, snapshot);
      return snapshot as Inputs;
    } catch (error) {
      const field = error instanceof PayloadError ? error.field : undefined;
      throw new StudioRequestError(
        "Inputs do not match the pinned workflow contract.",
        undefined,
        undefined,
        "invalid_inputs",
        "not_sent",
        field,
      );
    }
  }

  async function verifyRun(
    run: Run,
    runId: string,
    signal?: AbortSignal,
  ): Promise<Run> {
    if (
      run.id !== runId ||
      run.release_id !== release.id ||
      run.release_digest !== release.digest ||
      run.version !== release.version ||
      run.workflow_name !== release.material.spec.name
    )
      throw invalidRelease("The Studio run did not match the pinned release.");
    try {
      checkPayload(release.material.spec.inputs, run.inputs);
      if (
        !shape.review &&
        (run.approval ||
          run.status === "awaiting_review" ||
          run.status === "rejected")
      )
        throw new PayloadError();
      if (!run.result) return run;
      const publishNodes = Object.entries(run.receipts).filter(
        ([, receipt]) => receipt === run.result!.receipt_id,
      );
      const publish = publishNodes[0]?.[0];
      const fields = shape.publishes.get(publish);
      if (
        publishNodes.length !== 1 ||
        !fields ||
        [...shape.publishes.keys()].filter((node) =>
          Object.hasOwn(run.receipts, node),
        ).length !== 1
      )
        throw new PayloadError();
      const last = run.steps.at(-1);
      if (
        last?.node_id !== publish ||
        last.status !== "completed" ||
        last.receipt_id !== run.result.receipt_id ||
        Object.keys(run.result.fields).length === 0
      )
        throw new PayloadError();
      checkPayload(fields, run.result.fields);
    } catch {
      throw invalidRelease(
        "The Studio run did not match the pinned workflow schema.",
      );
    }
    if (shape.review) {
      if (
        run.result.review !== "approved" ||
        run.approval?.status !== "approved" ||
        !Object.hasOwn(run.receipts, shape.review.id)
      )
        throw invalidRelease(
          "The Studio result did not match the required approval.",
        );
      // Applications verify their own result and approval summary.
      let { fields, origins } = run.result;
      if (client.usesApplicationIdentity !== true) {
        const saved = await client.getReview(run.approval.review_id, signal);
        const packet = saved.packet;
        if (
          saved.status !== "approved" ||
          saved.packet_digest !== run.approval.packet_digest ||
          packet.run_id !== run.id ||
          packet.workflow_id !== release.workflow_id ||
          packet.release_id !== release.id ||
          packet.release_digest !== release.digest ||
          packet.node_id !== shape.review.id
        )
          throw invalidRelease(
            "The Studio result did not match the recorded approval.",
          );
        ({ fields, origins } = packet);
      }
      // A certified workflow saves what was reviewed less its labelled AI draft. The
      // type is the one the release carries, or a built-in one for a reserved ID.
      const approved = approvedResult(
        release.material.spec,
        fields,
        origins,
        shape.types,
      );
      if (
        !approved ||
        canonicalJson(approved.fields) !== canonicalJson(run.result.fields) ||
        canonicalJson(approved.origins) !== canonicalJson(run.result.origins)
      )
        throw invalidRelease(
          "The Studio result did not match the recorded approval.",
        );
    } else if (run.result.review !== "pending") {
      throw invalidRelease(
        "The Studio result did not match the pinned workflow review policy.",
      );
    }
    return run;
  }

  function verifyDependencyReceipt(receipt: Receipt): void {
    const spec = release.material.spec;
    const node = spec.nodes.find(({ id }) => id === receipt.node_id);
    const matchesPin = (first: unknown, second: unknown) =>
      first === undefined || second === undefined
        ? first === second
        : canonicalJson(first) === canonicalJson(second);
    try {
      if (!matchesPin(node?.logic, receipt.logic?.pin)) throw new PayloadError();
      if (receipt.logic) {
        const definition =
          spec.logic_definitions?.[receipt.logic.pin.digest]?.definition;
        if (definition?.evaluator !== receipt.logic.evaluator)
          throw new PayloadError();
        if (!receipt.logic.error)
          checkPayload(
            logicFieldList(definition.output_fields),
            receipt.payload,
          );
      }
    } catch {
      throw invalidRelease(
        "The Studio dependency evidence did not match the pinned definition.",
      );
    }
  }

  function reopen(runId: string): WorkflowRunHandle<Outputs> {
    if (!matches(runId, runIdPattern))
      throw invalidRequest("Invalid Studio run identifier.");
    async function inspect(signal?: AbortSignal): Promise<Run> {
      await verify();
      return verifyRun(await client.inspect(runId, signal), runId, signal);
    }
    async function getEvents(options?: RunEventOptions): Promise<RunEventPage> {
      await verify();
      const page = await client.getRunEvents(runId, options);
      if (
        page.release_id !== release.id ||
        page.release_digest !== release.digest
      )
        throw invalidRelease(
          "The Studio events did not match the pinned release.",
        );
      return page;
    }
    return Object.freeze({
      id: runId,
      inspect,
      getEvents,
      eventPages: (options?: RunEventPageOptions) =>
        iterateEventPages(getEvents, options),
      async observe(
        options?: WatchRunOptions,
      ): Promise<WorkflowOutcome<Outputs>> {
        for await (const run of watchSnapshots(runId, inspect, options)) {
          if (!settled(run)) continue;
          switch (run.status) {
            case "completed":
              return {
                state: run.status,
                run: run as CompletedRun,
                fields: run.result!.fields as Outputs,
                approved: run.result!.review === "approved",
              };
            case "awaiting_review":
            case "rejected":
            case "blocked":
              return {
                state: run.status,
                run,
                approved: false,
              } as WorkflowOutcome<Outputs>;
          }
        }
        throw new StudioWaitTimeout(runId);
      },
      async trace({
        receiptId,
        ...options
      }: WorkflowTraceOptions = {}): Promise<EvidenceTrace> {
        const run = await observe(runId, options.signal, () =>
          inspect(options.signal),
        );
        const selected =
          receiptId ??
          run.result?.receipt_id ??
          [...run.steps].reverse().find((step) => step.receipt_id)?.receipt_id;
        if (selected === undefined)
          return { receipts: [], truncated: false, cycles: [] };
        if (!Object.values(run.receipts).includes(selected))
          throw invalidRequest("Choose a receipt from this run.");
        const trace = await client.traceEvidence(runId, selected, options);
        const result = trace.receipts[0];
        if (
          trace.receipts.some(
            (receipt) =>
              receipt.run_id !== runId ||
              receipt.release_digest !== release.digest ||
              run.receipts[receipt.node_id] !== receipt.id,
          ) ||
          (run.result?.receipt_id === selected &&
            (!result ||
              result.operation_id !== "publish" ||
              canonicalJson(result.payload) !==
                canonicalJson(run.result.fields)))
        )
          throw invalidRelease(
            "The Studio evidence did not match the pinned run and release.",
          );
        trace.receipts.forEach(verifyDependencyReceipt);
        return trace;
      },
    });
  }

  return Object.freeze({
    validateInputs,
    checkRelease,
    async submit(
      inputs: Inputs,
      options: { requestKey: string; recovery?: boolean },
    ): Promise<WorkflowRunHandle<Outputs>> {
      const { requestKey, recovery } = options ?? {};
      if (!matches(requestKey, requestKeyPattern))
        throw invalidRequest("Invalid Studio request key.");
      let snapshot: Fields;
      try {
        snapshot = validateInputs(inputs) as Fields;
        await verify();
      } catch (error) {
        if (!(error instanceof StudioRequestError)) throw error;
        throw new StudioRequestError(
          error.message,
          error.statusCode,
          requestKey,
          error.code,
          "not_sent",
          error.field,
          error.nodeId,
        );
      }
      const run = await client.submitRun(release.id, snapshot, requestKey, { recovery });
      try {
        await verifyRun(run, run.id);
      } catch (error) {
        throw new StudioRequestError(
          "Studio admission could not be verified. Inspect history before retrying.",
          error instanceof StudioRequestError ? error.statusCode : undefined,
          requestKey,
          error instanceof StudioRequestError ? error.code : "invalid_response",
          "unknown",
        );
      }
      return reopen(run.id);
    },
    async getRequestStatus(requestKey: string): Promise<RequestStatus> {
      if (!matches(requestKey, requestKeyPattern))
        throw invalidRequest("Invalid Studio request key.");
      await verify();
      const status = await client.getRequestStatus(requestKey);
      if (status.state === "accepted") await reopen(status.run_id).inspect();
      return status;
    },
    async giveUpRequest(requestKey: string): Promise<RequestStatus> {
      if (!matches(requestKey, requestKeyPattern))
        throw invalidRequest("Invalid Studio request key.");
      await verifyForWrite(requestKey);
      const status = await client.giveUpRequest(requestKey);
      if (status.state === "accepted") await reopen(status.run_id).inspect();
      return status;
    },
    reopen,
  });
}
