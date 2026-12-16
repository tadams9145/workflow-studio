# Workflow Studio architecture

Follow a change from a draft to a reviewed result. For a first contribution, use the [invoice example](type-kit/invoice-discrepancy.md) to trace a type or the [pricing walkthrough](DEMO.md) to trace a request. The diagrams show responsibilities and decisions. The linked source defines the precise wire and storage contracts.

## 1. Components

```mermaid
flowchart LR
    UI[Studio web client] --> API[Studio API]
    SDK[Python and TypeScript callers] --> API
    API --> Gov[Catalog and release governance]
    API --> Run[Runtime and worker]
    Gov --> Store[(Studio store)]
    Run --> Store
    Run --> Graph[Generic workflow graph]
    Run --> Pricing[Pricing admission and review]
    Graph --> Broker[Broker interface]
    Pricing --> Broker
    Broker --> Sources[Approved sources]
    Broker --> Model[Configured model]
```

The [web client](../studio-ui/src) and [SDK callers](guides/sdk-guide.md) share the [API](../packages/workflow-studio-server/src/workflow_studio_server/api.py). The server validates inputs and permissions. The [runtime](../packages/workflow-studio-server/src/workflow_studio_server/runtime.py) coordinates durable work. Only the active writer advances it.

[Generic workflows](../packages/workflow-studio-server/src/workflow_studio_server/graph.py) compile validated definitions to LangGraph. [Pricing admission](../packages/workflow-studio-server/src/workflow_studio_server/pricing_v2/admission.py) handles source references and its own evidence operations. Both use [broker interfaces](../packages/workflow-studio-server/src/workflow_studio_server/broker) for external work. Local development uses synthetic sources and scripted responses. Keep model proposals distinct from source facts, rule findings and human decisions.

## 2. From draft to release

```mermaid
stateDiagram-v2
    [*] --> Draft
    Draft --> Published: Submit version
    Published --> Active: Independent activation
    Published --> Declined: Decline
    Published --> Quarantined: Suspend
    Active --> Quarantined: Suspend
    Quarantined --> Published: Restore for review
    Active --> Retired: Retire
    Quarantined --> Retired: Retire
    Declined --> [*]
    Retired --> [*]
```

[Builder and Python](reference/workflow-authoring-ownership.md) can read a draft. Its owning surface edits it. Submission freezes the definition and case evidence for that version. Further edits belong to the draft. The [transition table](../packages/workflow-studio-server/src/workflow_studio_server/interfaces/versions.py) calls a submitted version `published` and a suspended version `quarantined`. Restoring a version returns it to review.

[Governance](../packages/workflow-studio-server/src/workflow_studio_server/governance.py) checks independence and approved parts. Activation reruns cases. Production also requires certification. Only active releases take new requests. Work already accepted keeps its exact release and type version. Consult [version handling](../packages/workflow-studio-server/src/workflow_studio_server/versions.py) before changing how waiting work is closed.

## 3. Request, recovery and decision

```mermaid
sequenceDiagram
    participant C as Caller
    participant S as Studio
    participant W as Worker
    participant R as Reviewer
    C->>S: Submit with original key and inputs
    S->>S: Record request binding
    S-->>C: Request reference
    opt Uncertain acknowledgement
        C->>S: Look up original key
        S-->>C: Binding or unresolved outcome
    end
    W->>S: Claim durable work and check eligibility
    alt Admission refused
        S-->>C: Refusal on status read
    else Admitted for review
        W->>S: Record evidence and review packet
        R->>S: Read packet and decide
        alt Stale evidence
            S-->>R: Refresh and review current packet
        else Approved
            S-->>C: Reviewed result on readback
        else Returned
            S-->>C: Reason with no approved result
        end
    end
```

This is the pricing path. A reference can precede admission. Verify its binding before consuming a result. When a lookup is inconclusive, preserve the key and inputs. A fresh key risks a second submission. See the [pricing contract](reference/pricing-application-api.md). Downstream consumers must deduplicate their own effects.

The [scheduler](../packages/workflow-studio-server/src/workflow_studio_server/store/due.py) selects due work. For graph recovery, preserve the order of checkpoint writes and resume the saved interrupt. For pricing, [operation records](../packages/workflow-studio-server/src/workflow_studio_server/pricing_v2/operations.py) preserve intent, reservations and receipts across a retry. A different packet or a stale source requires another review before approval.

## 4. Identity and access

```mermaid
flowchart TD
    Local[Local fixture session] --> Caller[Resolved caller and workspace]
    Hosted[Verified hosted identity] --> Caller
    Caller --> Rights{Required right?}
    Rights -->|No| Deny[Refuse]
    Rights -->|Yes| Scope{In scope where required?}
    Scope -->|No| Deny
    Scope -->|Yes| Action{Requested operation}
    Action -->|Read| Content{Entitled to content?}
    Content -->|Yes| Audit[Record content read and return permitted fields]
    Content -->|No| Outline[Permitted outline only or refusal]
    Action -->|Write| Rules[Enforce operation and separation rules]
```

The [hosted entry point](../packages/workflow-studio-server/src/workflow_studio_server/hosted.py) selects sign-in. [Roles](../packages/workflow-studio-server/src/workflow_studio_server/roles.py) grant actions. [Scope grants](../packages/workflow-studio-server/src/workflow_studio_server/scope_grants.py) limit records by type, such as a pricing division or invoice department. [Content access](../packages/workflow-studio-server/src/workflow_studio_server/content_access.py) distinguishes a run outline from its evidence. Being able to list a run does not imply permission to read the packet or decide it. Test direct API refusals, including self-review.

## 5. Managed Azure topology

```mermaid
flowchart LR
    User[Approved browser or client] -->|HTTPS| Studio[Studio Container App]
    Entra[Microsoft Entra ID] -->|Identity| Studio
    Studio -->|Internal| Broker[Broker Container App]
    Broker -.-> Mock[Optional synthetic source]
    Studio --> DB[(PostgreSQL)]
    Migrate[Migration job] --> DB
    Studio --> Vault[Key Vault]
    Ring[Key ring job] --> Vault
    Studio --> Monitor[Application telemetry]
    Studio -->|Audit anchors| Rule[Data collection rule]
    Rule --> Logs[Log Analytics]
```

This is the intended managed configuration. The VM is a development and operator workstation. Its network access alone says nothing about the reachability of an application or job. The [foundation](../deploy/platform/foundation.bicep), [access grants](../deploy/platform/access.bicep) and [applications](../deploy/platform/applications.bicep) separate infrastructure, identity and runtime changes. The jobs have distinct identities. Serialize key changes. The internal mock is optional and limited to nonproduction.

Local Studio runs on loopback with SQLite and a local anchor journal. Keep the store, matching keys and anchors together during recovery. Managed environments require independent proof of signed images, database access, remote anchor reconciliation, telemetry and restore. Follow [Azure setup](AZURE-SETUP.md) and the [operations runbooks](runbooks/README.md) for those checks.
