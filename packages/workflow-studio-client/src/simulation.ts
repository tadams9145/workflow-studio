import { invalidRequest } from "./errors.js";
import type { RunEvent, RunEventPage } from "./events.js";
import type {
  Transport,
  TransportOptions,
  TransportResponse,
} from "./transport.js";

export type SimulationFault =
  | "before_dispatch_timeout"
  | "after_dispatch_timeout"
  | "malformed_acknowledgement"
  | "review_expired"
  | "operation_unavailable"
  | "disconnect";

type SimulationResponse =
  | TransportResponse
  | ((
      options: TransportOptions,
    ) => TransportResponse | Promise<TransportResponse>);

export type SimulationStep = { method: string; path: string } & (
  | {
      fault?: "after_dispatch_timeout" | "malformed_acknowledgement";
      response: SimulationResponse;
    }
  | {
      fault:
        | "before_dispatch_timeout"
        | "review_expired"
        | "operation_unavailable"
        | "disconnect";
      response?: never;
    }
);

export type SimulationStats = {
  attempted: number;
  dispatched: number;
  remaining: number;
};

export type WorkflowSimulation = {
  readonly transport: Transport;
  stats(): SimulationStats;
  assertComplete(): void;
};

export function simulationResponse(
  text: string,
  status = 200,
): TransportResponse {
  return {
    status,
    text: async () => text,
    json: async () => JSON.parse(text),
  };
}

/** Run an explicit in-memory transport script in a consumer test. */
export function createSimulationTransport(
  steps: readonly SimulationStep[],
): WorkflowSimulation {
  if (!Array.isArray(steps) || steps.length < 1 || steps.length > 64)
    throw new Error("Supply one to 64 synthetic transport steps.");
  const script = steps.map((step) => ({ ...step }));
  let attempted = 0;
  let dispatched = 0;
  let position = 0;
  let unexpected = false;
  const transport: Transport = async (path, options) => {
    attempted += 1;
    const step = script[position];
    if (!step || step.method !== options.method || step.path !== path) {
      unexpected = true;
      throw invalidRequest("The simulation received an unexpected request.");
    }
    position += 1;
    if (step.fault === "before_dispatch_timeout")
      throw invalidRequest("The simulated request timed out before dispatch.");
    if (step.fault === "disconnect")
      throw new Error("The simulated connection dropped.");
    dispatched += 1;
    if (step.fault === "review_expired")
      return simulationResponse('{"code":"review_expired"}', 409);
    if (step.fault === "operation_unavailable")
      return simulationResponse('{"code":"release_unavailable"}', 409);
    const reply =
      typeof step.response === "function"
        ? await step.response(options)
        : step.response;
    if (step.fault === "after_dispatch_timeout")
      throw new Error("The simulated response timed out after dispatch.");
    if (step.fault === "malformed_acknowledgement")
      return simulationResponse("{", reply.status);
    return reply;
  };
  return Object.freeze({
    transport,
    stats: () => ({
      attempted,
      dispatched,
      remaining: script.length - position,
    }),
    assertComplete() {
      if (unexpected || position !== script.length)
        throw new Error(
          "The simulation did not consume the expected requests.",
        );
    },
  });
}

export type EventDeliveryFault = "duplicate" | "out_of_order" | "disconnect";

/** Deliver metadata locally with a controlled fault for consumer tests. */
export function* simulateEventDelivery(
  page: RunEventPage,
  { fault }: { fault: EventDeliveryFault },
): Generator<RunEvent, void, void> {
  const events = page.events;
  switch (fault) {
    case "duplicate":
      if (events[0]) yield events[0];
      yield* events;
      return;
    case "out_of_order":
      if (events.length < 2)
        throw new Error("Two events are required to reorder delivery.");
      yield events[1];
      yield events[0];
      yield* events.slice(2);
      return;
    case "disconnect":
      if (events[0]) yield events[0];
      throw new Error("The simulated event delivery disconnected.");
    default:
      throw new Error("Unknown simulated event delivery fault.");
  }
}
