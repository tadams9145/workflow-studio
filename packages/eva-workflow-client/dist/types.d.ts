export type Scalar = string | number | boolean;
export type JsonValue = Scalar | null | JsonValue[] | {
    [key: string]: JsonValue;
};
export type ValueSchema = {
    type: "string" | "number" | "integer" | "boolean" | "object" | "array";
    nullable?: boolean;
    enum?: Scalar[];
    format?: "date" | "decimal" | null;
    properties?: FieldSpec[];
    items?: ValueSchema | null;
    max_items?: number;
};
export type FieldSpec = ValueSchema & {
    name: string;
    required?: boolean;
};
export type Binding = {
    source: string;
    field: string;
    path?: string[];
};
export type Step = {
    id: string;
    kind: "operation" | "condition" | "publish" | "review" | "logic" | "subworkflow" | "extension";
    child?: ChildPin;
    extension?: LogicPin;
    logic?: LogicPin;
    review?: {
        expires_after_seconds: number;
        evidence_max_age_seconds: number;
    };
    label: string;
    operation: string | null;
    bindings: Record<string, Binding>;
    equals: Scalar | null;
    position: {
        x: number;
        y: number;
    };
};
export type EdgeSpec = {
    source: string;
    target: string;
    port: "next" | "yes" | "no" | "approved";
};
export type Workflow = {
    schema_version: 1 | 2 | 3 | 4;
    logic_definitions?: Record<string, LogicFrozen>;
    child_releases?: Record<string, FrozenRelease>;
    extensions?: Record<string, WorkflowExtension>;
    id: string;
    name: string;
    description: string;
    inputs: FieldSpec[];
    example_input: Record<string, JsonValue>;
    nodes: Step[];
    edges: EdgeSpec[];
    /** The certified type this workflow was built as. Left out when it has none. */
    certified_type?: TypePin;
};
/** Names a certified type and the exact definition a workflow was built with. */
export type TypePin = {
    id: string;
    version: number;
    digest: string;
};
/** One block a workflow of a certified type may contain. */
export type TypeRole = {
    role: string;
    node: string;
    label: string;
    detail: string;
    kind: "condition" | "operation" | "review" | "publish" | "logic";
    operation: string | null;
    logic_id: string | null;
    required: boolean;
    ai_draft: boolean;
    connect: string;
    draft_use: string;
};
/** A certified type as it is stored and carried: its blocks and the graphs it accepts. */
export type CertifiedTypeDefinition = {
    schema_version: 1;
    id: string;
    version: number;
    label: string;
    noun: string;
    description: string;
    workflow_id: string | null;
    code_prefix: string;
    roles: TypeRole[];
    variants: Workflow[];
};
export type LogicExpression = {
    id: string;
    op: "ref";
    name: string;
} | {
    id: string;
    op: "literal";
    type: "integer" | "decimal" | "date" | "string" | "boolean" | "null";
    value: Scalar | null;
} | {
    id: string;
    op: "div" | "round";
    args: LogicExpression[];
    scale: number;
    rounding: "half_even" | "half_up";
} | {
    id: string;
    op: "field" | "set_field" | "map" | "filter" | "missing_ids";
    args: LogicExpression[];
    field: string;
} | {
    id: string;
    op: "group_sum";
    args: LogicExpression[];
    field: string;
    value_field: string;
} | {
    id: string;
    op: "lookup";
    args: LogicExpression[];
    table: string;
} | {
    id: string;
    op: "add" | "sub" | "mul" | "eq" | "ne" | "lt" | "le" | "gt" | "ge" | "and" | "or" | "not" | "if" | "missing" | "is_null" | "coalesce" | "in" | "concat" | "length" | "to_decimal" | "to_integer" | "sum";
    args: LogicExpression[];
};
export type LogicExpected = {
    kind: "output";
    outputs: Record<string, JsonValue>;
} | {
    kind: "input_error" | "evaluation_error";
    code: string;
    field?: string;
    clause_id?: string;
};
export type LogicCase = {
    id: string;
    inputs: Record<string, JsonValue>;
    expect: LogicExpected;
};
export type LogicDefinition = {
    id: string;
    label: string;
    description: string;
    language: "eva.logic/1";
    evaluator: string;
    profile: "bounded/1";
    inputs: FieldSpec[];
    output_fields: FieldSpec[];
    constraints: Record<string, {
        minimum: number;
    }>;
    derived: {
        id: string;
        name: string;
        expr: LogicExpression;
    }[];
    table: {
        rows: {
            id: string;
            when: LogicExpression;
            outputs: Record<string, LogicExpression>;
        }[];
        otherwise: Record<string, LogicExpression>;
    } | null;
    outputs: Record<string, LogicExpression>;
    cases: LogicCase[];
    references?: Record<string, {
        version: number;
        fields: FieldSpec[];
        rows: Record<string, JsonValue>[];
        key: string;
    }>;
    provenance?: {
        source: string;
        source_digest: string;
    };
};
export type LogicPin = {
    id: string;
    version: number;
    digest: string;
};
export type ChildPin = {
    release_id: string;
    release_digest: string;
};
export type WorkflowExtension = {
    id: string;
    version: number;
    label: string;
    inputs: FieldSpec[];
    outputs: FieldSpec[];
    dependencies: [];
    limits: {
        max_steps: number;
        max_bytes: number;
        timeout_ms: number;
    };
} & ({
    kind: "wasm_i32";
    effect: "pure";
    permissions: [];
    implementation: {
        module_base64: string;
        export_name: "run";
    };
} | {
    kind: "synthetic_service";
    effect: "write";
    permissions: ["synthetic_ledger_write"];
    implementation: {
        adapter: "synthetic-ledger/1";
    };
});
export type LogicFrozen = LogicPin & {
    definition: LogicDefinition;
};
export type LogicSaveRequest = {
    revision: number;
    visibility: "private" | "shared";
    workflow_id: string | null;
    definition: LogicDefinition;
    case_reasons: Record<string, string>;
};
export type LogicDraft = LogicSaveRequest & {
    id: string;
    digest: string;
};
export type LogicSummary = LogicDraft | {
    id: string;
    visibility: "shared";
    workflow_id: null;
    digest: string;
    version: number;
    label: string;
};
export type LogicUsage = {
    workflow_id: string;
    node_id: string;
    version: number;
    digest: string;
} & ({
    revision: number;
    release_id?: never;
} | {
    release_id: string;
    revision?: never;
});
export type LogicExplanation = {
    entries: Record<string, JsonValue>[];
    selected_row: string | null;
    truncated: boolean;
};
export type LogicAcknowledgement = {
    digest: string;
    analyzer: "unique/1";
};
export type LogicCaseIssue = {
    code: string;
    message: string;
    field?: string;
    clause_id?: string;
};
export type LogicTestRequest = {
    revision: number;
    digest: string;
    cases?: LogicCase[];
};
export type LogicTestResult = {
    revision: number;
    digest: string;
    evaluator: string;
    passed: boolean;
    cases: {
        id: string;
        passed: boolean;
        expect: LogicExpected;
        actual: LogicExpected & {
            explanation: LogicExplanation;
            budget: Record<string, number>;
        };
    }[];
    coverage: {
        rows: string[];
        otherwise: boolean;
    };
    analysis: {
        status: "proven" | "defect" | "inconclusive";
        analyzer: "unique/1";
        issues: LogicCaseIssue[];
        otherwise_reachable: boolean | null;
    };
};
export type LogicPublishRequest = {
    revision: number;
    digest: string;
    acknowledgement?: LogicAcknowledgement;
};
export type Draft = {
    spec: Workflow;
    revision: number;
    saved_at: string;
};
export type Operation = {
    schema_version?: 1 | 2;
    id: string;
    label: string;
    description: string;
    connection: string;
    inputs: FieldSpec[];
    outputs: FieldSpec[];
    example_input: Record<string, JsonValue>;
    fixture_response: Record<string, JsonValue>;
    fixture_cases?: {
        inputs: Record<string, JsonValue>;
        response?: Record<string, JsonValue> | null;
        error?: "fixture_unavailable" | "stale_source" | null;
    }[];
};
export type CatalogItem = {
    operation: Operation;
    status: "draft" | "approved";
    request_schema: object;
    response_schema: object;
    endpoint: string;
};
export type Issue = {
    code: string;
    message: string;
    node_id: string | null;
    field: string | null;
};
export type Release = {
    id: string;
    workflow_id: string;
    version: number;
    digest: string;
    created_at: string;
};
export type FrozenRelease = Release & {
    material: {
        spec: Workflow;
        operations: Record<string, Operation>;
        team: string;
        /** The definition the workflow is pinned to, and only then. */
        certified_type?: CertifiedTypeDefinition;
    };
};
export type RunStep = {
    sequence: number;
    node_id: string;
    label: string;
    status: "started" | "completed" | "blocked";
    time: string;
    invocation_id?: string;
    receipt_id?: string;
    outcome?: string;
    code?: string;
};
export type Run = {
    id: string;
    workflow_name: string;
    release_id: string;
    release_digest: string;
    version: number;
    status: "queued" | "running" | "recovering" | "awaiting_review" | "completed" | "blocked" | "rejected";
    approval?: {
        review_id: string;
        packet_digest: string;
        status: "pending" | "approved" | "rejected" | "expired";
    };
    inputs: Record<string, JsonValue>;
    steps: RunStep[];
    receipts: Record<string, string>;
    result: {
        fields: Record<string, JsonValue>;
        origins: Record<string, string>;
        receipt_id: string;
        review: "pending" | "approved";
    } | null;
    reason: {
        code: string;
        message: string;
    } | null;
    created_at: string;
    finished_at: string | null;
    execution?: {
        mode: "durable";
        attempt: number;
        max_attempts: 3 | 6;
        next_node: string | null;
        step_attempts: Record<string, number>;
        events: {
            sequence: number;
            code: "submitted" | "worker_started" | "recovery_queued" | "retry_scheduled" | "completed" | "blocked" | "review_waiting" | "review_decided" | "review_rejected";
            time: string;
        }[];
    };
};
export type ChildRun = ChildPin & {
    node_id: string;
    run_id: string;
    status: Run["status"];
};
export type ChildEvidence = ChildPin & {
    run_id: string;
    receipt_id: string;
    result_digest: string;
};
export type ExtensionEvidence = {
    pin: LogicPin;
} & ({
    kind: "wasm_i32";
} | {
    kind: "synthetic_service";
    intent_key: string;
    reconciled?: boolean;
});
export type ServiceIntent = {
    run_id: string;
    node_id: string;
    status: "confirmed" | "unconfirmed";
    intent_key: string;
};
/** What the configured model adapter answered. It never decides anything. */
export type ModelEvidence = {
    status: "candidate" | "refused" | "unavailable";
    requested_model: string;
    served_model: string;
};
export type Receipt = {
    id: string;
    node_id: string;
    run_id: string;
    invocation_id: string;
    operation_id: string;
    origin: string;
    content_digest: string;
    request_digest: string;
    release_digest: string;
    captured_at: string;
    integrity: "verified";
    model?: ModelEvidence;
    child?: ChildEvidence;
    extension?: ExtensionEvidence;
    logic?: {
        pin: LogicPin;
        evaluator: string;
        explanation: LogicExplanation;
        error?: Extract<LogicExpected, {
            code: string;
        }>;
    };
    payload: Record<string, JsonValue>;
    lineage: Record<string, {
        receipt_id: string | null;
        source: string;
        field: string;
        path?: string[];
        origin: string;
        value_digest: string;
    }>;
};
export type Scenario = {
    name: string;
    inputs: Record<string, JsonValue>;
    status: "completed" | "blocked" | "awaiting_review";
    expected_fields: Record<string, JsonValue>;
    reason: string | null;
};
export type WorkflowBundle = {
    format: "eva.workflow.bundle";
    version: 1 | 2;
    content: {
        workflow: Workflow;
        operations: Operation[];
        tests: Scenario[];
        /** The definition the workflow is pinned to, and only then. */
        certified_type?: CertifiedTypeDefinition;
    };
    digest: string;
};
export type ImportPreview = {
    workflow: Workflow;
    operations: Operation[];
    tests: Scenario[];
    valid: boolean;
    issues: Issue[];
};
export type DecisionRequest = {
    packet_digest: string;
    decision: "approve" | "reject";
    reason: string;
    idempotency_key: string;
};
export type ReviewRecord = {
    packet: {
        schema_version: 1;
        id: string;
        run_id: string;
        workflow_id: string;
        release_id: string;
        release_digest: string;
        node_id: string;
        submitter: string;
        fields: Record<string, JsonValue>;
        origins: Record<string, string>;
        receipt_digests: Record<string, string>;
        created_at: string;
        expires_at: string;
        evidence_max_age_seconds: number;
    };
    packet_digest: string;
    status: "pending" | "approved" | "rejected" | "expired";
    decision: (DecisionRequest & {
        id: string;
        reviewer: string;
        role: "reviewer";
        decided_at: string;
    }) | null;
};
export type OperationRecord = {
    operation: Operation;
    status: "draft" | "approved";
};
export type ConnectorPack = {
    id: string;
    version: string;
    operations: Operation[];
};
export type ConnectorRegistration = {
    id: string;
    version: string;
    operations: string[];
    status: "draft";
};
export type ValidationReport = {
    valid: boolean;
    issues: Issue[];
};
export type RunSummary = Pick<Run, "id" | "workflow_name" | "version" | "status" | "created_at" | "reason">;
export type WatchRunOptions = {
    timeoutMs?: number;
    intervalMs?: number;
    maxPolls?: number;
    signal?: AbortSignal;
};
export type TraceEvidenceOptions = {
    maxDepth?: number;
    maxReceipts?: number;
    signal?: AbortSignal;
};
export type EvidenceTrace = {
    receipts: Receipt[];
    truncated: boolean;
    cycles: string[];
};
