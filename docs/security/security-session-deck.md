# Security design review

Design baseline from 11 December 2026. The status and counts below describe the dated test register. Verify the current identity, role and deployment settings independently for the target tenant.

## Purpose and status

The session asks the customer's security team to read the design and say what is missing. It is not a claim that the design is built.

- **Built today:** the pricing demo and a second business type, on one Mac, with synthetic data, a scripted model and fixture sources. Roles with independence rules, row-level tamper checks, the validators and the Linux gate script are tested.
- **The target:** two services (`studio` and `broker`), PostgreSQL with one writer, token sign-in, a hash-chained audit record with anchors, a signed pipeline. Wave 7 and wave 8 build it. This deck draws the target.
- **Not connected, by decision:** any write to SAP or Springboard, any copy of traces or results to an analytics platform, email or chat, agent-to-agent or MCP endpoints (`PR-05`, `DA-13`).
- **Everything simulated is labelled** where a person sees it and listed in `docs/DEMO.md`.

---

## System context

```mermaid
flowchart LR
  subgraph People
    AN["Analyst, rule owner"]
    RO["Release owner, auditor"]
    RQ["Requester, reviewer"]
    DV["Developer"]
  end
  APP["Calling application\n(engineer's code using the client project)"]
  ENTRA["Microsoft Entra ID"]
  subgraph Product["Workflow Studio"]
    STUDIO["studio\ninterface, API, records, engine"]
    BROKER["broker\ncalls to sources and models"]
    DB[("PostgreSQL")]
  end
  MODEL["Model route\nthe customer's model-serving gateway"]
  SAP["SAP, through the integration layer\nread only"]
  SALES["Sales data platform\nread only, wave 11"]
  MON["Azure Monitor"]
  SOC["Customer security log"]
  ADO["Azure DevOps\nrepository, pipeline, package feed"]

  People -->|"sign in"| ENTRA
  APP -->|"sign in as an application"| ENTRA
  People -->|"use the Studio"| STUDIO
  APP -->|"submit requests, read results"| STUDIO
  STUDIO --> DB
  STUDIO -->|"fixed operations only"| BROKER
  BROKER --> MODEL
  BROKER --> SAP
  BROKER --> SALES
  STUDIO -->|"metadata and audit anchors"| MON
  BROKER -->|"metadata only"| MON
  MON --> SOC
  DB -.->|"resource logs, by the customer's policy"| SOC
  ADO -->|"deploys and checks"| STUDIO
```

- The model route is the customer's own model-serving gateway (`AR-08`). A model call is the only thing that goes to it.
- The customer's existing AI platform is not connected until the working session with its team is held (`DA-12`).

---

## Production: the target

```mermaid
flowchart TB
  subgraph Corp["Customer network"]
    USER["Staff browser"]
    CALLER["Calling application"]
    WAF["Customer web application firewall"]
    FW["Hub firewall\noutbound allowlist"]
  end
  subgraph RG["Production resource group, East US 2"]
    subgraph VNET["Spoke virtual network"]
      subgraph SAPIM["Subnet: API Management"]
        APIM["API Management\nchecks token, passes call on"]
      end
      subgraph SCAE["Subnet: studio environment, internal only"]
        STUDIO["studio\n1 replica"]
        JOBS["jobs\nmigrate, rotate-key"]
      end
      subgraph SBRK["Subnet: broker environment, internal only"]
        BROKER["broker\n1 to 2 replicas"]
      end
      subgraph SPE["Subnet: private endpoints"]
        PEDB["PostgreSQL"]
        PEKV["Key vault"]
        PEACR["Registry"]
      end
    end
    LOG["Log Analytics and\nApplication Insights"]
  end
  ENTRA["Microsoft Entra ID"]
  OUT["Model gateway\nIntegration layer"]
  PIPE["Pipeline agent"]

  USER --> WAF --> APIM
  CALLER --> WAF
  APIM --> STUDIO
  STUDIO --> PEDB
  STUDIO --> BROKER
  STUDIO --> PEKV
  BROKER --> PEKV
  BROKER --> FW --> OUT
  JOBS --> PEDB
  JOBS --> PEKV
  STUDIO --> LOG
  BROKER --> LOG
  STUDIO --> FW
  FW --> ENTRA
  PIPE --> PEACR
  PIPE -->|"deploy"| RG
```

- No resource has a public endpoint. The two services run in separate container environments, each in its own subnet, so the network can tell them apart.
- **This drawing is not confirmed.** Nothing is known yet about production's network. The owner asks the customer for a production landing zone (`IN-01`, `IN-02`).

---

## Development and test

```mermaid
flowchart TB
  subgraph Corp["Customer's corporate network"]
    USER["Staff browser"]
    CALLER["Calling application"]
  end
  ENTRA["Microsoft Entra ID"]
  subgraph NET["Customer's non-production network: isolated, no firewall"]
    subgraph SSTU["Subnet: studio environment, public address limited to corporate ranges and the pipeline's address"]
      STUDIO["studio\n1 replica"]
      JOBS["jobs\nmigrate, rotate-key"]
    end
    subgraph SBRK["Subnet: broker environment, internal only. Test has it. Development runs these two in the studio environment"]
      BROKER["broker\n1 to 2 replicas"]
      MOCK["mock source"]
    end
    subgraph SPE["Subnet: private endpoints"]
      PEDB["PostgreSQL"]
      PEKV["Key vault"]
      PEACR["Registry, where its tier allows"]
    end
    subgraph SAG["Subnet: build agents"]
      PIPE["Pipeline jobs\nAzure Pipelines, the customer's pool"]
    end
    NAT["NAT gateway\noutbound, limited by rules on each subnet"]
  end
  LOG["Log Analytics and\nApplication Insights"]
  OUT["Model gateway\nIntegration layer"]

  USER -->|"HTTPS, from corporate ranges"| STUDIO
  CALLER --> STUDIO
  USER --> ENTRA
  STUDIO --> PEDB
  STUDIO --> BROKER
  STUDIO --> PEKV
  BROKER --> PEKV
  BROKER -.-> MOCK
  BROKER --> NAT --> OUT
  STUDIO --> NAT
  NAT --> ENTRA
  JOBS --> PEDB
  JOBS --> PEKV
  STUDIO --> LOG
  BROKER --> LOG
  PIPE --> PEACR
  PIPE -->|"smoke check"| NAT
  NAT -->|"arrives at studio's public address"| STUDIO
```

- The network exists and is the customer's. Nothing links it to the corporate network, and it has no firewall. Staff reach `studio` at a public address that answers corporate ranges and the pipeline's own address only. There is no gateway (`IN-02`, `IN-03`).
- `studio` validates every token itself, so it depends on nothing in front of it.
- In development the two services share one container environment, and `studio` is kept from sources and models by holding no credential, not by the network (`IN-04`).

---

## Inside `studio`

```mermaid
flowchart TB
  IN["Incoming call"] --> AUTH["Identity\nvalidate token, check blocks,\nmap roles to rights and scopes"]
  AUTH --> API["API layer\nroutes, limits, input checks"]
  API --> AUTHORING["Authoring\ndrafts, cases, validation, summary"]
  API --> REC["Recording, the Trusted API\nversions, approvals, admission,\ndecisions, results, audit chain"]
  API --> READ["Read views\nruns, packets, evidence"]
  ENGINE["Engine and worker\nadmits and claims runs, runs steps,\npauses for review"] --> REC
  ENGINE --> RULES["Rules\nrule language and evaluator"]
  ENGINE --> BC["Broker client"]
  AUTHORING --> REH["Case runner\nin-memory store, built-in actors,\nrecorded examples"]
  REC --> REH
  TYPES["Type packs\naccepted graphs, policy, forms, cases"] --> AUTHORING
  TYPES --> REC
  AUTHORING --> STORE
  REC --> STORE["Storage interface\nrow check, the lease, the one writing connection"]
  READ --> STORE
  ENGINE -->|"run state and checkpoints only"| STORE
  STORE --> PG[("PostgreSQL\nor SQLite locally")]
  BC --> BROKER["broker service"]
```

- Recording is the only writer of authority records, and a test scans for any other (`AR-03`).
- The engine writes only run state. Runs execute only in the worker (`AR-25`).
- The broker client is the only code that can cause a call to leave the service.
- Every request passes identity first, and every route declares the right it needs.

---

## Connections

One row for each connection in production, which is the target, and two that exist only below production (C-04, C-18 do not). The baseline is the least each connection must keep.

| ID | From → to | Opens it | What moves | Baseline |
|---|---|---|---|---|
| C-01 | Browser → Entra ID | Browser | Sign-in; tokens back | TLS 1.2 or higher; OpenID Connect code flow with proof key; the customer's sign-in policy; Microsoft's public endpoint |
| C-02 | Browser → firewall → API Management | Browser | Interface files; API calls and answers | TLS 1.2 or higher; bearer token from C-01; private, staff network only |
| C-03 | Calling application → firewall → API Management | The application | Requests in; status and results back | TLS 1.2 or higher; Entra application token carrying WorkflowCaller; private |
| C-04 | API Management → `studio` | API Management | As C-02 and C-03 | TLS 1.2 or higher; the caller's token passed through and validated again by `studio`; `studio` accepts this subnet only. Not below production |
| C-05 | `studio` → PostgreSQL | `studio` | Every record | TLS 1.2 or higher; port 5432; `studio`'s managed identity, no password; private endpoint |
| C-06 | `studio` → `broker` | `studio` | An operation's name and inputs; its result back | TLS 1.2 or higher; `studio`'s managed identity token carrying BrokerCaller, and `broker` accepts no other; private |
| C-07 | `broker` → model route | `broker` | Prompt text out; the model's answer back | TLS 1.2 or higher; Entra token issued to `broker`'s identity, no stored key; through the hub firewall |
| C-08 | `broker` → integration layer → SAP | `broker` | Read requests out; records and attachments back | TLS 1.2 or higher; the integration layer's client credentials, without a stored secret if that layer allows; no write operation exists; private route through the hub |
| C-09 | `broker` → sales data platform (wave 11) | `broker` | Fixed queries out; rows back | TLS 1.2 or higher; a read-only service identity; private route |
| C-10 | `studio` and `broker` → key vault | Each | `studio`: the key ring. `broker`: a source secret, if one exists | TLS 1.2 or higher; each service's managed identity, scoped to its own secret, read only; private endpoint |
| C-11 | `studio` and `broker` → Azure Monitor | Each | Logs, metrics, traces, metadata only; audit anchors from `studio` | TLS 1.2 or higher; managed identity, shared keys off; private link where the hub provides it |
| C-12 | `studio` and `broker` → Entra ID | Each | Token requests; `studio` also fetches Entra's public signing keys | TLS 1.2 or higher; managed identity; through the hub firewall allowlist |
| C-13 | Container environment → registry | The environment | Images | TLS 1.2 or higher; each workload's managed identity, pull only; private endpoint |
| C-14 | Pipeline → registry, Azure management and the package feed | Pipeline agent | Images by digest; deployments; package files | TLS 1.2 or higher; the service connection's federated identity, no stored secret |
| C-15 | Migration job → PostgreSQL | The job | Schema changes | TLS 1.2 or higher; port 5432; the job's own identity, the only one allowed to change the schema; private endpoint |
| C-16 | Azure Monitor and some resources → customer security log | Per the customer's policy | Security-relevant logs | Customer-run: the customer's policy sets it |
| C-17 | `broker` → mock source (development and test only) | `broker` | Synthetic records, marked as synthetic | TLS 1.2 or higher; `broker`'s identity; inside the broker's environment |
| C-18 | API Management → Entra ID | API Management | Entra's public signing keys | TLS 1.2 or higher; none needed, the keys are public; through the hub firewall allowlist. Not below production |
| C-19 | Calling application → Entra ID | The application | Token requests | TLS 1.2 or higher; a workload identity, or client credentials; Microsoft's public endpoint |
| C-20 | Rotation job → key vault | The job | The key ring, read and written back as a new version | TLS 1.2 or higher; the job's own identity, which reaches that one secret and nothing else; private endpoint |
| C-21 | `studio` → Log Analytics | `studio` | Its own audit anchors, read back | TLS 1.2 or higher; `studio`'s managed identity with read access to that one table; private link where the hub provides it |
| C-22 | Pipeline → the front door | Pipeline agent | The smoke check's calls | TLS 1.2 or higher; the pipeline's own identity, which holds WorkflowCaller; below production the call leaves by the outbound gateway and arrives at `studio`'s public address |

**Legend.** Every line is TLS 1.2 or higher. "Opens it" is the side that starts the connection. "Managed identity" is an identity assigned to the workload, with no stored secret. "Private" means a private endpoint or the private network, not a public address. In development and test the front door is `studio`'s own ingress, limited to corporate ranges and the pipeline's address; C-04 and C-18 do not exist there. A change to a baseline goes to the owner.

---

## Identity

| Role | Rights | Notes |
|---|---|---|
| Analyst | read, author, publish | Builds and submits workflows of certified types |
| RuleOwner | read, author_rule | Writes rules; cannot approve them |
| ReleaseOwner | read, approve_tool, activate, manage_releases, read_audit | Approves parts; activates, suspends, restores, retires and declines; registers calling applications; grants scopes; blocks callers |
| Requester | read, submit | Submits requests |
| Reviewer | read, review | Approves or returns |
| Developer | read, submit, author, author_uncertified, author_rule, publish | Never combined with ReleaseOwner |
| Auditor | read, read_audit, read_evidence | Reads the audit record and, within scope, request content |
| WorkflowCaller (application) | submit, read own requests | Limited to the workflows it is registered for |
| BrokerCaller (application) | None in `studio` | Held only by `studio`'s own identity, so that `broker` can tell its caller |

- The table is the target. Today's build has the first six roles and no `read_audit` right; the Auditor and the two application roles arrive with lanes 7C and 7E.
- A person whose roles combine an authoring right with a releasing right gets no rights. That is built and tested.
- Rights say what a person may do. Scope grants say on which requests.
- A release owner can block any caller at once.
- Sign-in modes: `local` (a developer's machine only), `entra-header` (the two sandbox apps), `entra-token` (development, test and production).
- Service identities: one managed identity for each workload, none shared, none with a stored secret. `studio` cannot reach a source or a model or change the schema. `broker` cannot reach the database or call `studio`.

---

## A request, from submission to result

```mermaid
sequenceDiagram
  actor Q as Requester or calling application
  actor V as Reviewer
  participant S as studio API
  participant W as studio worker
  participant B as broker
  participant X as Source and model
  participant D as Database
  Q->>S: Submit a request to an active version, with a request key
  S->>D: Record the request under the caller and key
  S-->>Q: A reference. The request is being admitted
  W->>B: Read the record's header
  B->>X: Fixed read
  X-->>B: Records
  B-->>W: Records, with their source and time
  W->>W: Refuse if the submitter's scope does not cover it
  W->>D: Admit the request and queue the run, unless one is open for that record
  W->>B: Read the rest
  W->>W: Run the rules
  W->>D: Record intent to call the model
  W->>B: Extract, or draft
  B->>X: Prompt
  X-->>B: Text, or a refusal
  B-->>W: Output and which model answered, or why not
  W->>D: Record the receipt, labelled as AI-proposed or an AI draft
  W->>D: Open a review packet, pause the run
  V->>S: Open the packet
  S->>W: If the evidence is older than the limit, queue a fresh read
  W->>B: Read the source again, and run the rules again if it changed
  S-->>V: Request, rule findings, AI output marked as such, and what changed
  V->>S: Approve, or return with a reason
  S->>S: Refuse if V submitted or raised the request, or the evidence is stale
  S->>S: Refuse if the version is suspended, declined, or retired past its period
  S->>D: Record the decision and requeue the run, in one transaction
  W->>D: On approval, save one result without AI text
  Q->>S: Read the status or the result
```

Nothing in Release 1 writes outside the database, so nothing can be sent twice. A decision and its requeue are one transaction, and no message carries a decision (`AR-05`).

---

## Releasing the software

```mermaid
sequenceDiagram
  participant G as Repository in Azure DevOps
  participant P as Azure Pipelines
  participant Reg as Registry
  participant E as Environment
  actor M as Named approver
  G->>P: Change merged to main
  P->>P: Run the whole gate on Linux, and the storage suite on PostgreSQL
  P->>P: Build images, check them, list components, scan
  P->>Reg: Sign and push by digest, to development's registry
  P->>E: Deploy to development: verify signatures, migration job, then the new revision
  Note over E: The new revision is a standby until the old one stops.
  P->>E: Run the smoke check, as the pipeline's own identity
  Note over P,E: Where development has rehearsal applications, both rehearsals run here too.
  M->>P: Approve test
  P->>E: Copy the same digests into test's registry, verify, deploy, and run the smoke check
  M->>P: Approve production
  P->>E: Copy the same digests into production's registry, verify, deploy, and run the smoke check
```

The named approver is the delivery lead, and each approval is an approval check on the pipeline's environment.

---

## Telemetry and what is never sent

- **Sent:** for each request, the route's template, the status, the time and the caller's role; for each step, its type, operation ID, status and time; for each broker call, the call ID and the attempt; counts of refusals; queue length; whether this process is the writer; audit anchors.
- **Never sent:** a request or response body, a query value, a prompt, an attachment, a result, a person's name or email.
- A test plants a marker in a request, an attachment and a model answer, runs a full review and searches every exported log, trace and metric for it.
- The health address returns no data. Any detail beyond "up" needs sign-in.

---

## Tamper evidence

- Each row keeps a keyed check. Audit records are also chained by hash, and every authority record names its audit record. The two are written together.
- After every audit record, and every hour, an anchor goes to the monitoring service: the number, hash, time, action, object and actor, with no content.
- An alert rule in the monitoring service, outside `studio`, fires on a number that goes backwards, on two hashes for one number, and on two hours of silence.
- A verifier inside `studio` checks the chain and that every authority record has its audit record.
- **What it does not detect:** someone who holds the signing key and can write to the database can add a row with a valid check. Someone who can also send anchors as `studio` can extend the chain. They cannot remove or rewrite what was anchored without the alert. Anchors last only as long as the monitoring workspace does. `06-SPECS.md` section 5 says all of this in full.

---

## Supply chain and the pipeline

- Pinned and hashed dependencies, from one private feed. A component list for every image. A block on high and critical known vulnerabilities that have a fix. Secret scanning on every change.
- Images are built only by the pipeline, signed with a key that is held in a vault and used there and never read, and deployed by digest. A signature is checked before every deployment and again after a release is copied into a higher environment's registry.
- In test and production only the pipeline's identity can push an image or change a revision. In the sandbox and development, everyone with the contributor role on the group can, so an alert is the control there, and both hold synthetic data only.
- Test and production each sit behind a named approval.
- The pipeline signs in through a federated service connection with no stored secret.

---

## Threats and what is left over

The threat model gives, for each threat, what stops it, what detects it, the test and what is left over. The list is in `threat-model.md`.

| ID | Threat |
|---|---|
| TM-01 | Hostile text or files aimed at the model or the parser |
| TM-02 | A hostile or mistaken analyst, rule owner or release owner |
| TM-03 | A stolen token, or a removed role that has not yet expired |
| TM-04 | A compromised calling application |
| TM-05 | A script in a signed-in person's browser |
| TM-06 | A compromised `studio` asking `broker` for what it has no reason to ask |
| TM-07 | A compromised `broker` changing a record or returning a false one |
| TM-08 | An operator with database access, or one who also holds the signing key |
| TM-09 | Whoever can purge the monitoring workspace, and so the anchors |
| TM-10 | The pipeline's identity, and a rehearsal application outside development |
| TM-11 | A person inside the corporate ranges with no role |
| TM-12 | Anything else in the non-production network, by the shared outbound address |
| TM-13 | An ID token, or a token for the wrong service |
| TM-14 | Anyone with the contributor role who can push an image or change a revision |
| TM-15 | One registration shared by the sandbox apps and development |
| TM-16 | Development reaching test in the same network |
| TM-17 | The copy of a release between registries |
| TM-18 | Whoever can administer the image-signing vault |
| TM-19 | Development while its database and key vault are public behind sign-in |
| TM-20 | What leaves the non-production network, where subnet rules stand in for a firewall |
| TM-21 | What the model gateway keeps of a prompt or an answer |
| TM-22 | The environment inventory in the repository |
| TM-23 | A tampered image or dependency |
| TM-24 | A restore to an earlier state |

---

## Test results

The register in `test-register.md` places each of the 43 tests of the first review, the eight the plan adds and the two checks lane 8C adds. 47 rows in all. Nothing here is a claim about a test that has not run.

| Status | Rows |
|---|---|
| built | 4 |
| partial | 11 |
| planned | 25 |
| ends-with-removal | 3 |
| not-applicable | 4 |

- 15 rows cite tests that were run and passed on 11 December 2026, on one Mac with synthetic data.
- The rest are not run: they are planned by a named lane, removed with the code they concern, or not applicable.
- Procedures for the tests that need a deployed environment are written (`procedures.md`) and have not been followed. No environment has been tested.

---

## What we ask of the customer's security team

From `09-GATES.md`, with the position we hold meanwhile:

- Accept two services, with recording inside `studio` and one enforced writer (`AR-02`, `AR-03`).
- Accept that operator actions run inside `studio` or as jobs, with no shell access to the database (`AR-28`).
- Accept the audit design and what it does not detect (`SE-03`).
- Accept what the broker does and does not protect (`SE-13`).
- Say who holds the database's encryption key. It cannot be changed after the first production database (`SE-07`).
- Provide just-in-time elevation and a break-glass account (`ID-10`).
- Accept that below production `studio` is reached at a public address limited to corporate ranges and the pipeline's address, with no gateway in front (`IN-02`, `IN-03`).
- Accept development in the sandbox's shape until its subnet exists, with the database and key vault reachable from public networks behind sign-in, and synthetic sources only.
- Accept one registration shared by the sandbox apps and development (`ID-12`, `SE-09`).
- Name who gives the security sign-off when a type is certified (`PR-07`).
- Review the platform once, and each new type as a change (`SE-11`).

---

## What is simulated

As of 9 December 2026, from `05-PLAN.md` section 1: everything proven is proven on one Mac with test identities. The product has not run in Azure. The model is a scripted stand-in, sources are fixtures, and the data is synthetic. A screen that shows a stand-in says so, and `docs/DEMO.md` lists each one.
