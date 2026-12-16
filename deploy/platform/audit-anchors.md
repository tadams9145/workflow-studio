# The audit anchor stream: what the templates declare for lane 7E

Lane 8A · connections C-11 and C-21 (`04-ARCHITECTURE.md` section 5) · `06-SPECS.md` section 5, items 4 and 5 · SE-03 · written on paper

Lane 7E proposed this contract and these templates now declare it. **Nothing here has been compiled or deployed, and no service was called.** Every value below is a name or a shape. No real value is in the repository: the workspace's customer id, the rule's immutable id and the ingestion address are read from the first pass at the keyboard and passed to the third.

## What the templates declare

| What | Name or shape | Where |
|---|---|---|
| Table | `StudioAuditAnchors_CL`, a custom table of the environment's workspace | `modules/monitoring.bicep` |
| Stream | `Custom-StudioAuditAnchors_CL` (the table's name, as the Logs Ingestion API names it) | the same file, from the table's name |
| Way in | One data collection rule, `kind: Direct`, no transformation, one flow, stream to table | the same file |
| Endpoint | The rule's own ingestion address, or a data collection endpoint the platform team made, passed in for a private path | `dataCollectionEndpointId`, empty by default |
| Retention | The audit record's, `auditRetentionInDays` (365 by default), for the table's own life and total | the same file |
| Sampling | None: the table is its own, written by the rule, and nothing on that path samples. It is never sampled | the same file |
| Who writes | `studio`'s managed identity alone, with Monitoring Metrics Publisher scoped to the rule | `access.bicep` |
| Who reads | `studio`'s managed identity alone, with a custom role: `Microsoft.OperationalInsights/workspaces/read`, `Microsoft.OperationalInsights/workspaces/query/read` and `Microsoft.OperationalInsights/workspaces/tables/data/read` with a version 2.0 assignment condition limited to `StudioAuditAnchors_CL` | `access.bicep` |
| Who is given nothing | `broker`, `migrate`, `rotate-key`, the mock source and the pipeline | `access.bicep` |
| Watched from outside | Three alert rules over the table, which need nothing from `studio` | `modules/alerts.bicep` |

The columns, once for the table and for the stream:

| Column | Type |
|---|---|
| `TimeGenerated` | datetime |
| `StoreId` | string |
| `Team` | string |
| `Sequence` | long |
| `Hash` | string |
| `Entry` | string |

## What `studio` is given

Three settings, all identifiers passed at deployment and never in a parameter file. They are named in `setting-names.json` in the state "planned lane 7E", and lane 7A's rename is one edit there.

| Setting | Value | Comes from |
|---|---|---|
| `STUDIO_AUDIT_WORKSPACE_ID` | The workspace's customer id (a UUID), for reading anchors back | The first pass's output `auditWorkspaceId` |
| `STUDIO_AUDIT_INGESTION_ENDPOINT` | The HTTPS origin anchors are sent to: the rule's own address, or the endpoint's when one was passed in | `auditIngestionEndpoint`; with an endpoint passed in, the operator reads that endpoint's address |
| `STUDIO_AUDIT_DCR_ID` | The rule's immutable id, which starts `dcr-` | `auditDcrId` |

- **There is no setting for the managed identity's client id.** The deployment already sets `AZURE_CLIENT_ID` to `studio`'s identity, and a credential that takes it needs nothing more. Use that, and do not add `STUDIO_AUDIT_CLIENT_ID`.
- **`STUDIO_AUDIT_ANCHOR_FILE` is never set.** Production refuses it (`hosted.py`), and no template sets it anywhere.
- **The broker is told nothing of anchors.**
- The settings are set in every environment, because every environment has the table and the rule. The hosted development profile keeps its existing local journal configuration.
- The production build registers the monitor adapter. Startup requires the three anchor settings, the managed identity and a matching write-and-read canary in the configured table. Production startup also requires the existing hosted dependencies.

## Tokens and roles, as the templates assume them

| Use | Audience | Role |
|---|---|---|
| Send an anchor | `https://monitor.azure.com` | Monitoring Metrics Publisher, scoped to the rule (the public built-in role, named in `access.bicep`) |
| Read anchors back | `https://api.loganalytics.io` | The custom role above, scoped to the workspace, which opens one table's query |

The request to send is `POST {STUDIO_AUDIT_INGESTION_ENDPOINT}/dataCollectionRules/{STUDIO_AUDIT_DCR_ID}/streams/Custom-StudioAuditAnchors_CL`, and the request to read is `POST https://api.loganalytics.io/v1/workspaces/{STUDIO_AUDIT_WORKSPACE_ID}/query`, with a query over the one table. The adapter sends with `api-version=2023-01-01` and queries through the `v1` workspace endpoint.

## The two clocks

Lane 7E's writer sends two times, and the rules use each for what it is:

| Clock | What it is | Used for |
|---|---|---|
| `TimeGenerated` | The `sent_at` of each delivery attempt: the first delivery, a retry or replay, and the hourly heartbeat. Every copy of an anchor has its own | The window of every rule, and the silence rule |
| `Entry.time` | The original journal event time, hash-bound, the same on every copy, a restored entry's included. It is a member of the JSON text in `Entry` | The order the backwards rule reads, as `AnchorTime` |

The rule definition is an identity transformation, so neither is altered on the way in, and the runtime never uses the service's own `ingestion_time()`. **An earlier version of this document asked for `TimeGenerated` to be the anchor's own time. That advice is withdrawn.** It would have put a heartbeat of an old head outside the silence rule's two-hour window, and the rule would have said nothing had arrived while the stream was alive.

## The numbers are per store and team, and repeats are expected

The journal's sequence belongs to one (`StoreId`, `Team`), as 7E says, so the alerts judge a number only beside its own pair. All three rules read rows with a `Sequence` above 0 and no others.

- **Going backwards** is read per (`StoreId`, `Team`), in the order of the original event time, `AnchorTime`, with the `Sequence` as the tie-break for anchors made at one time. Identical anchors, the same (`StoreId`, `Team`, `Sequence`, `Hash`), are collapsed first. Because the order is the original time and not the delivery time, a retry, a replay or a heartbeat of an old record keeps its place, even when its first delivery is outside the window. A newly made entry with a lower number and a later original time is a step back.
- **Two hashes for one number** is per (`StoreId`, `Team`, `Sequence`) and counts distinct hashes, so repeats of one anchor are nothing.
- **Silence** counts every fresh copy, repeats and heartbeats included, because a heartbeat is exactly what shows the stream is alive. It uses `TimeGenerated`, so a copy counts when it is sent, whatever the age of the anchor it carries. The current rule counts the workspace stream as a whole. Activity in one team can keep it quiet while another team is silent.

## Large entries: part rows

For entries over 64 KiB, the adapter sends parts with a negative `Sequence` equal to the negated anchor sequence and the original store, team and hash. Each part's `Entry` contains a zero-based `part` index and base64 `data` from the canonical audit metadata. After the adapter verifies every part by reading it back, it writes the positive-sequence manifest. Its `Entry` contains `parts` and the original `time`, checked against the hash-bound entry during reconstruction. The manifest carries the dispatch timestamp for the delivery attempt in `TimeGenerated`. Parts use the same table and retention period as their manifest. Every alert filters for a `Sequence` above 0, so parts alone leave the stream silent. Backend restore requires complete, exact reconstruction.

## Studio's startup budget

At start in production `studio` opens the database and binds the stream to its store identity. The adapter writes a canary and polls for a matching read-back with a 420-second polling budget. A temporary query failure during polling preserves the same probe and deadline. An invalid witness still fails immediately. The startup probe, which asks the readiness question, now has a window of at least **525 seconds**: a first check after 30 seconds, then one every 55 seconds, ten failures in all. The platform's own limit on that count is the most the planning session knew of, so the period carries the budget. Only the startup probe is longer: liveness and readiness check a running container as fast as before. The two numbers are `startupInitialDelaySeconds` and `startupPeriodSeconds` in `modules/studio-app.bicep`. The polling budget excludes setup and individual request timeouts. The platform's limits on both probe parameters are listed under Not checked.

## The startup probe, and what the alerts count

The probe writes and reads a row with `Sequence = 0` and a reserved `StoreId`. The three alert rules count only rows with a `Sequence` above 0, so the probe is never an anchor, a gap, or a hash conflict, and the rules need neither the reserved `StoreId` nor anything from `studio`. Take care of **latency**: a row sent to a custom table is not readable at once, and the delay is the platform's, usually minutes. A probe that reads back what it wrote must wait for it or tolerate its absence in a way that fails closed and says why. The adapter fails startup when it cannot verify the canary. Ingestion latency remains a hosted check.

## Operator validation

Nothing here ran in a workspace. The scenario tests run the rules' own query text through a small interpreter of the one subset of Kusto they use (`deploy/tests/kql_subset.py`) against synthetic rows, with each rule's window applied to `TimeGenerated`. That shows what the rules are written to do. It does not show what the service does. An operator validates these, and each is **not run** here:

- **The window.** That a scheduled query rule limits the query to rows whose `TimeGenerated` lies in its window, and does not use `ingestion_time()`. Everything above rests on it.
- **Evaluation and ingestion latency.** A row sent at one time is readable only after the platform's ingestion latency, and a rule may run before it lands or after the platform's evaluation delay. A delivery that arrives later than the window leaves is never seen by a rule: a heartbeat delayed past about an hour and three quarters would trip the two-hour silence rule, which is the right answer for a stream that late and is worth knowing.
- **Nulls and ties.** That Kusto sorts a null `AnchorTime` where the interpreter does, and that equal keys give an answer the tie-break makes irrelevant. A row whose `Entry` has no readable `time` is not expected from the writer, has no fallback, and would sort by the platform's null rule.
- **`prev()` and `todatetime`.** That `prev()` after `order by` reads the previous row as the interpreter does, that `todatetime` reads the ISO times the writer sends, and that `parse_json` works on a cell at its size limit.
- **Cross-window cases.** A step back or a conflict is seen only beside a copy of the older record delivered inside the rule's window. If every copy of the older record was delivered outside the window, the rule does not see it. A head that stops arriving as a heartbeat for longer than six hours leaves nothing to compare a later, lower number with. The studio's own verifier, which reads its anchors back, and the audit-chain alert are the backstop. Whether the six-hour window is enough is the operator's call, and the tests hold the limit so that it is not forgotten.
- **Whole-system behaviour.** That a real stream of anchors, heartbeats, retries and parts, through the real rule, gives these answers.

## Not checked

Confirm each item in the target workspace. Template compilation alone cannot demonstrate runtime behavior.

- That a custom table can be made with a schema through the template, at its API version.
- That a data collection rule of kind `Direct` is accepted at its API version, that its ingestion address is the rule's `endpoints.logsIngestion`, and that the stream declared with the table's name is the stream the table takes.
- That Monitoring Metrics Publisher scoped to a rule is what lets an identity send to it.
- That the custom role opens a single table's query, and whether the query API also needs a general query right that would open more. If it does, the design needs the owner, because SE-03 and C-21 say "that one table".
- That the Logs Ingestion and query audiences are as above.
- That the platform team's outbound rules for the monitoring service tag cover both addresses (`platform-team-input-list.md` section 3), and which address the private path replaces in production.
- That no sampling or transformation applies on this path.
- The platform's limits on a startup probe's delay, period and failure count, and that its window works as read here: the first check after the delay, then one period for each further failure.

## Platform handoff

Confirm the table, ingestion rule and three runtime settings. For a private path confirm the platform endpoint in `dataCollectionEndpointId` with the network team.
