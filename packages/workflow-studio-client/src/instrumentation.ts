import { matches, releaseIdPattern } from "./release-contract.js";
import type { Run } from "./types.js";
import { runStatus } from "./wire.js";

const operations = [
  "submit_run",
  "get_run",
  "get_run_events",
  "get_evidence",
] as const;
export type StudioOperation = (typeof operations)[number];
export type StudioInstrumentationEvent = {
  operation: StudioOperation;
  status: "ok" | "error" | Run["status"];
  durationMs: number;
  runId?: string;
  releaseId?: string;
  stepId?: string;
};
export type StudioInstrumentation = (
  event: Readonly<StudioInstrumentationEvent>,
) => void | Promise<void>;
export type ClientOptions = { instrumentation?: StudioInstrumentation };

export type StudioTracer = {
  startSpan(
    name: string,
    options: { attributes: Record<string, string | number>; startTime: number },
  ): { end(time?: number): void };
};
type Metadata = Pick<
  StudioInstrumentationEvent,
  "runId" | "releaseId" | "stepId"
>;
type Summary = Metadata & { status?: Run["status"] };

const maxDuration = 300000;
const runPattern = /^run_[a-f0-9]{24}$/;
const stepPattern = /^[a-z][a-z0-9_.-]{0,63}$/;

function safeEvent(
  event: StudioInstrumentationEvent,
): StudioInstrumentationEvent | undefined {
  const { operation, status, durationMs, runId, releaseId, stepId } = event;
  if (
    !operations.includes(operation) ||
    (status !== "ok" && status !== "error" && !runStatus(status)) ||
    !Number.isFinite(durationMs) ||
    durationMs < 0 ||
    durationMs > maxDuration
  )
    return undefined;
  return {
    operation,
    status,
    durationMs,
    ...(matches(runId, runPattern) ? { runId } : {}),
    ...(matches(releaseId, releaseIdPattern) ? { releaseId } : {}),
    ...(matches(stepId, stepPattern) ? { stepId } : {}),
  };
}

export async function instrument<T>(
  hook: StudioInstrumentation | undefined,
  operation: StudioOperation,
  metadata: Metadata,
  action: () => Promise<T>,
  summarize: (result: T) => Summary,
): Promise<T> {
  if (!hook) return action();
  const start = performance.now();
  const finish = (
    status: StudioInstrumentationEvent["status"],
    summary: Metadata,
  ) => {
    const durationMs = Math.min(
      maxDuration,
      Math.max(0, Math.round(performance.now() - start)),
    );
    const event = safeEvent({
      ...metadata,
      ...summary,
      operation,
      status,
      durationMs,
    });
    if (event)
      void Promise.resolve()
        .then(() => hook(Object.freeze(event)))
        .catch(() => {});
  };
  let value: T;
  try {
    value = await action();
  } catch (error) {
    try {
      finish("error", {});
    } catch {}
    throw error;
  }
  try {
    const summary = summarize(value);
    finish(summary.status ?? "ok", summary);
  } catch {}
  return value;
}

/** Adapt a caller-owned tracer without loading OpenTelemetry or configuring export. */
export function createOpenTelemetryInstrumentation(
  tracer: StudioTracer,
): StudioInstrumentation {
  return (input) => {
    try {
      const event = safeEvent(input);
      if (!event) return;
      const end = Date.now();
      const attributes: Record<string, string | number> = {
        "workflow_studio.status": event.status,
        "workflow_studio.duration_ms": event.durationMs,
      };
      if (event.runId) attributes["workflow_studio.run_id"] = event.runId;
      if (event.releaseId) attributes["workflow_studio.release_id"] = event.releaseId;
      if (event.stepId) attributes["workflow_studio.step_id"] = event.stepId;
      tracer
        .startSpan(`workflow_studio.${event.operation}`, {
          attributes,
          startTime: end - event.durationMs,
        })
        .end(end);
    } catch {
      // Instrumentation is optional and cannot affect the operation result.
    }
  };
}
