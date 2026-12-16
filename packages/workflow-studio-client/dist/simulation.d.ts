import type { RunEvent, RunEventPage } from "./events.js";
import type { Transport, TransportOptions, TransportResponse } from "./transport.js";
export type SimulationFault = "before_dispatch_timeout" | "after_dispatch_timeout" | "malformed_acknowledgement" | "review_expired" | "operation_unavailable" | "disconnect";
type SimulationResponse = TransportResponse | ((options: TransportOptions) => TransportResponse | Promise<TransportResponse>);
export type SimulationStep = {
    method: string;
    path: string;
} & ({
    fault?: "after_dispatch_timeout" | "malformed_acknowledgement";
    response: SimulationResponse;
} | {
    fault: "before_dispatch_timeout" | "review_expired" | "operation_unavailable" | "disconnect";
    response?: never;
});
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
export declare function simulationResponse(text: string, status?: number): TransportResponse;
/** Run an explicit in-memory transport script in a consumer test. */
export declare function createSimulationTransport(steps: readonly SimulationStep[]): WorkflowSimulation;
export type EventDeliveryFault = "duplicate" | "out_of_order" | "disconnect";
/** Deliver metadata locally with a controlled fault for consumer tests. */
export declare function simulateEventDelivery(page: RunEventPage, { fault }: {
    fault: EventDeliveryFault;
}): Generator<RunEvent, void, void>;
export {};
