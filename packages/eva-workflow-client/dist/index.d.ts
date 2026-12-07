export type * from "./types.js";
import type { CatalogItem, ChildRun, ConnectorPack, ConnectorRegistration, Draft, EvidenceTrace, Operation, OperationRecord, RunSummary, TraceEvidenceOptions, ValidationReport, WatchRunOptions, DecisionRequest, ReviewRecord, ImportPreview, JsonValue, LogicAcknowledgement, LogicDraft, LogicFrozen, LogicPublishRequest, LogicSaveRequest, LogicSummary, LogicTestRequest, LogicTestResult, LogicUsage, ServiceIntent, Release, Run, Receipt, Workflow, WorkflowBundle } from "./types.js";
export { StudioObservationAborted, StudioRequestError } from "./errors.js";
export type { RequestOutcome } from "./errors.js";
export { StudioWaitTimeout } from "./observation.js";
export { createLoopbackTransport } from "./transport.js";
export type { LoopbackTransport, LoopbackTransportOptions, Transport, TransportOptions, TransportResponse, } from "./transport.js";
import type { Transport } from "./transport.js";
import type { ReleaseContract } from "./release-contract.js";
import type { RunEventOptions, RunEventPage, RunEventPageOptions } from "./events.js";
import type { ClientOptions } from "./instrumentation.js";
export { createOpenTelemetryInstrumentation } from "./instrumentation.js";
export type { ClientOptions, StudioInstrumentation, StudioInstrumentationEvent, StudioOperation, StudioTracer, } from "./instrumentation.js";
export type { RunEvent, RunEventOptions, RunEventPage, RunEventPageOptions, } from "./events.js";
export { createSimulationTransport, simulationResponse, simulateEventDelivery, } from "./simulation.js";
export type { EventDeliveryFault, SimulationFault, SimulationStats, SimulationStep, WorkflowSimulation, } from "./simulation.js";
export { compareReleases, validateReleaseLock, } from "./release-compatibility.js";
export type { ReleaseCompatibilityChange, ReleaseCompatibilityReport, ReleaseCompatibilityStatus, ReleaseLockOptions, } from "./release-compatibility.js";
export { parseReleaseContract, parseWorkflowBundle, } from "./release-contract.js";
export { validateLogicDefinition, validateFrozenLogic, } from "./logic-contract.js";
export type { ExtensionManifestDigest, LogicManifestDigest, ReleaseContract, ReleaseManifest, } from "./release-contract.js";
export { bindWorkflow } from "./bound-workflow.js";
export type { BoundWorkflow, WorkflowOutcome, WorkflowRunHandle, WorkflowTraceOptions, } from "./bound-workflow.js";
export declare class Client {
    private transport;
    private csrf;
    private closed;
    private updatingSession;
    private readonly instrumentation?;
    constructor(transport: Transport & {
        close?(): void;
    }, { instrumentation }?: ClientOptions);
    close(): void;
    /** Internal namespace transport used by FinanceClient; no automatic retry. */
    financeRequest(method: string, path: string, body?: unknown, { recovery }?: {
        recovery?: boolean;
    }): Promise<unknown>;
    private call;
    private updateSession;
    signInFixture(accessCode: string): Promise<void>;
    reviews(): Promise<ReviewRecord[]>;
    getReview(reviewId: string, signal?: AbortSignal): Promise<ReviewRecord>;
    decideReview(reviewId: string, request: DecisionRequest, { recovery }?: {
        recovery?: boolean;
    }): Promise<ReviewRecord>;
    connect(): Promise<void>;
    catalog(): Promise<CatalogItem[]>;
    register(operation: Operation): Promise<OperationRecord>;
    registerConnector(pack: ConnectorPack): Promise<ConnectorRegistration>;
    logicDefinitions(): Promise<LogicSummary[]>;
    getLogicDefinition(logicId: string): Promise<LogicDraft>;
    saveLogicDefinition(logicId: string, request: LogicSaveRequest): Promise<LogicDraft>;
    testLogicDefinition(logicId: string, request: LogicTestRequest): Promise<LogicTestResult>;
    publishLogicDefinition(logicId: string, request: LogicPublishRequest): Promise<LogicFrozen>;
    logicVersions(logicId: string): Promise<LogicFrozen[]>;
    getLogicVersion(logicId: string, version: number): Promise<LogicFrozen>;
    logicUsage(logicId: string): Promise<LogicUsage[]>;
    validate(spec: Workflow): Promise<ValidationReport>;
    exportBundle(workflowId: string): Promise<WorkflowBundle>;
    history(): Promise<RunSummary[]>;
    save(spec: Workflow, expectedRevision: number): Promise<Draft>;
    previewImport(document: string): Promise<ImportPreview>;
    workflows(): Promise<Draft[]>;
    approveFixture(operationId: string): Promise<OperationRecord>;
    importBundle(bundle: WorkflowBundle): Promise<Draft>;
    logicImportComparisons(draft: Draft): Promise<{
        revision: number;
        comparisons: {
            id: string;
            version: number;
            digest: string;
            previous_version: number;
            previous_digest: string;
            cases: {
                id: string;
                before: Record<string, unknown>;
                after: Record<string, unknown> | null;
            }[];
        }[];
    }>;
    qualifyLogicImport(draft: Draft, acknowledgements?: Record<string, LogicAcknowledgement>, caseReasons?: Record<string, Record<string, string>>): Promise<LogicFrozen[]>;
    publish(workflowId: string, expectedRevision: number): Promise<Release>;
    run(releaseId: string, inputs: Record<string, JsonValue>, requestKey: string, { recovery }?: {
        recovery?: boolean;
    }): Promise<Run>;
    getRunChildren(runId: string, signal?: AbortSignal): Promise<ChildRun[]>;
    inspectServiceIntent(runId: string, nodeId: string, signal?: AbortSignal): Promise<ServiceIntent>;
    reconcileServiceIntent(runId: string, nodeId: string): Promise<ServiceIntent>;
    getReleaseContract(releaseId: string): Promise<ReleaseContract>;
    submitRun(releaseId: string, inputs: Record<string, JsonValue>, requestKey: string, { recovery }?: {
        recovery?: boolean;
    }): Promise<Run>;
    waitForRun(runId: string, timeoutMs?: number, intervalMs?: number): Promise<Run>;
    watchRun(runId: string, options?: WatchRunOptions): AsyncGenerator<Run, void, void>;
    private startRun;
    inspect(runId: string, signal?: AbortSignal): Promise<Run>;
    getRun(runId: string): Promise<Run>;
    getRunEvents(runId: string, { cursor, limit, signal }?: RunEventOptions): Promise<RunEventPage>;
    eventPages(runId: string, options?: RunEventPageOptions): AsyncGenerator<RunEventPage, void, void>;
    getEvidence(runId: string, receiptId: string): Promise<Receipt>;
    traceEvidence(runId: string, receiptId: string, { maxDepth, maxReceipts, signal }?: TraceEvidenceOptions): Promise<EvidenceTrace>;
    evidence(runId: string, receiptId: string, signal?: AbortSignal): Promise<Receipt>;
}
export { FinanceClient } from "./finance.js";
