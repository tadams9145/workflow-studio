export type * from "./types.js";
import type { CatalogItem, ConnectorPack, ConnectorRegistration, Draft, EvidenceTrace, Operation, OperationRecord, RunSummary, TraceEvidenceOptions, ValidationReport, WatchRunOptions, DecisionRequest, ReviewRecord, ImportPreview, JsonValue, LogicAcknowledgement, LogicDraft, LogicFrozen, LogicPublishRequest, LogicSaveRequest, LogicSummary, LogicTestRequest, LogicTestResult, LogicUsage, Release, ReleaseGovernance, RequestStatus, Run, Receipt, Workflow, WorkflowBundle } from "./types.js";
export { StudioObservationAborted, StudioRequestError } from "./errors.js";
export type { RequestOutcome } from "./errors.js";
export { StudioWaitTimeout } from "./observation.js";
export { createApplicationTransport, createLoopbackTransport } from "./transport.js";
export type { ApplicationTransportOptions, LoopbackTransport, LoopbackTransportOptions, Transport, TransportOptions, TransportResponse, } from "./transport.js";
import { callerRequest } from "./application-paths.js";
import type { ApplicationTransportOptions, Transport } from "./transport.js";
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
export { guidelineOutputFields, parseReleaseContract, parseWorkflowBundle, } from "./release-contract.js";
export { validateLogicDefinition, validateFrozenLogic, } from "./logic-contract.js";
export type { LogicManifestDigest, ReleaseContract, ReleaseManifest, } from "./release-contract.js";
export { bindWorkflow } from "./bound-workflow.js";
export { bindPricingWorkflow, PricingWorkflow } from "./pricing-workflow.js";
export type { PricingRequestHandle } from "./pricing-workflow.js";
export type { PricingFinding, PricingInputs, PricingKeyStatus, PricingRequestStatus, PricingResult, PricingRunStatus, } from "./pricing-wire.js";
export type { ReleaseEligibility } from "./release-binding.js";
export type { BoundWorkflow, WorkflowOutcome, WorkflowRunHandle, WorkflowTraceOptions, } from "./bound-workflow.js";
export declare class Client {
    private transport;
    private csrf;
    private applicationIdentity;
    private closed;
    private updatingSession;
    private sessionGeneration;
    private readonly instrumentation?;
    constructor(transport: Transport & {
        close?(): void;
    }, { instrumentation }?: ClientOptions);
    static application(origin: string, options: ApplicationTransportOptions & ClientOptions): Client;
    get usesApplicationIdentity(): boolean;
    [callerRequest](path: string, method?: "GET" | "POST", body?: unknown): Promise<unknown>;
    close(): void;
    /** Internal namespace transport used by FinanceClient; no automatic retry. */
    financeRequest(method: string, path: string, body?: unknown, { recovery }?: {
        recovery?: boolean;
    }): Promise<unknown>;
    /** Send once; while a standby answers not_writer, wait its retry time and repeat. A
     * standby refuses before anything changes, and a request key or the version a change was
     * based on keeps a repeat from landing twice. */
    private call;
    private callOnce;
    private updateSession;
    signInFixture(accessCode: string): Promise<void>;
    /** Preserve the public array API while validating each page before continuing. */
    private collection;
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
    activate(releaseId: string): Promise<ReleaseGovernance>;
    quarantine(releaseId: string): Promise<ReleaseGovernance>;
    restore(releaseId: string): Promise<ReleaseGovernance>;
    private releaseTransition;
    run(releaseId: string, inputs: Record<string, JsonValue>, requestKey: string, { recovery }?: {
        recovery?: boolean;
    }): Promise<Run>;
    getReleaseContract(releaseId: string): Promise<ReleaseContract>;
    submitRun(releaseId: string, inputs: Record<string, JsonValue>, requestKey: string, { recovery }?: {
        recovery?: boolean;
    }): Promise<Run>;
    getRequestStatus(key: string): Promise<RequestStatus>;
    giveUpRequest(key: string): Promise<RequestStatus>;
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
