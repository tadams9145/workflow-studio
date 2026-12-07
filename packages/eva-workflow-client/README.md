# @eva/workflow-client 0.10.0

Dependency-free TypeScript client for the synthetic EVA Studio API. The Node
package supports Node 22 and later. Install
the supplied tarball from your offline package source. The SDK uses only an
explicitly supplied transport. Studio runs the workflow, validates authoring
requests, and provides synthetic sessions and evidence.

```ts
import {
  Client,
  createLoopbackTransport,
  StudioRequestError,
} from "@eva/workflow-client";

const client = new Client(createLoopbackTransport("http://127.0.0.1:8788"));
const inputs = { request_id: "REQ-001" };
const requestKey = "quote-submit-001"; // Persist with releaseId and inputs.

try {
  await client.connect();
  const admitted = await client.submitRun(releaseId, inputs, requestKey);
  const run = await client.waitForRun(admitted.id);
  if (run.result) {
    const trace = await client.traceEvidence(run.id, run.result.receipt_id);
    console.log(trace.receipts.map((receipt) => receipt.id));
  }
} catch (error) {
  if (error instanceof StudioRequestError && error.outcome === "unknown") {
    // Inspect Studio history and retain error.requestKey for explicit replay.
  }
  throw error;
} finally {
  client.close();
}
```

Pass an explicit HTTP loopback address and port to `createLoopbackTransport`.
It owns an in-memory synthetic session cookie, uses bounded requests, and
rejects redirects. An injected transport can supply its own session,
timeouts, and lifecycle. It receives relative API paths and an optional
observation `AbortSignal`. `client.close()` closes transports that expose
`close()`. There are no implicit retries.

## Bind to a published workflow

Use the generated TypeScript module from the published release's integration
project. Its input and branch output types come from the pinned release.

```ts
import { bind } from "./workflow.js";

const workflow = bind(client);
const inputs = workflow.validateInputs(candidateInputs);
// Persist the release, inputs, and request key before dispatch.
const run = await workflow.submit(inputs, { requestKey });
// Persist run.id after admission so the application can reopen the run.
const outcome = await workflow.reopen(run.id).observe();

if (outcome.state === "completed" && outcome.approved) {
  const trace = await run.trace();
  // Use the approved fields and their evidence.
}
```

The client verifies the run's release identity and validates the output fields
for the publish step that completed. `observe()` stops at completion, a review
pause, rejection, or a blocked run. It accepts the same limits and cancellation
signal as `watchRun`. Legacy published workflows without review can complete
with `approved: false`. An approval-required workflow's completed result
is checked against its recorded review. `trace({ receiptId })` traces a
receipt from the inspected run. Without a receipt ID, it starts at the
published result or the latest available step receipt.

Use `client.getReleaseContract(releaseId)` to retrieve a verified, immutable
contract, or `parseReleaseContract(rawJson)` to load one from disk. An injected
transport should expose the original response via `text()` so the client can
verify the digest of Python-compatible number tokens.

## Certified workflow types

A workflow can name the certified type it was built as with `certified_type`, a
pin of the type's ID, version and digest. A release or a bundle whose workflow is
pinned carries that exact definition in its own `certified_type` entry, and one
whose workflow has no pin carries none. The client reads, verifies and writes
back both entries, and refuses a release or a bundle that departs from the type
that governs it: the definition it carries, or a built-in type that reserves its
workflow ID, such as the pricing review. The rules are those of the Python SDK,
so the same bytes are accepted or refused in both, with the same digest.

- A workflow with no type leaves the entry out. An empty entry is refused.
- A carried definition is written exactly as it is stored, with every entry
  present and each number in its stored form. Its digest is the pin's digest.
- A version-1 bundle that names or carries a type is read as the SDK stores it:
  an ordinary entry that was left out takes its default, and the digest is that
  of the stored form. A version-1 bundle with no type is read as written, as before.
- A definition, and a bundle or a release that carries one, holds no number
  outside ±(2^53 − 1). A bundle that carries one may nest 64 levels.
- A comparison with a type treats 1 and 1.0 as one number; a boolean equals only
  the same boolean.
- An unknown pin, a pin for another definition, and a definition beside a
  workflow that has no pin are refused. An unknown type is never treated as no type.
- An approval of a certified workflow saves what the reviewer saw less its one
  labelled AI draft, and every saved field must come from the caller, a
  synthetic source, a derived value or a human decision. A workflow that no type
  governs saves the exact packet.
- Any operation ID may use the `scripted-model` connection if it returns exactly
  one required, non-null text field. `model.summary.v1` keeps its earlier rule.
- `importBundle` and `exportBundle` hold a version-1 bundle to the type that
  governs it, including a workflow that belongs to a built-in type through its
  reserved ID alone. A bundle that names a type is checked and sent from a
  private copy, so what is sent is what was checked.

The built-in definitions are generated into the package from the same source as
the Python SDK's and cannot be changed by a caller.

One of these changes reaches a workflow with no type as well. The client now
accepts an operation on the `scripted-model` connection other than the built-in
`model.summary.v1` when it returns exactly one required, non-null text field, as
the SDK does. Earlier versions of the client refused every such operation. A
release that uses one, such as a ticket workflow with an AI summary of its own,
is refused by an earlier client and accepted by this one, so a project exported
for it fails an earlier client's `check-release.mjs` and passes this one's.

## Check a release candidate offline

`compareReleases(pinnedContract, candidateContract)` returns a versioned
report with `compatible`, `breaking`, or `review_required` status. Each
change includes a field path and remediation. The comparison accepts raw
contract JSON or contracts previously loaded with `parseReleaseContract` or
`getReleaseContract`. It checks whether previously valid inputs still fit the
candidate and whether candidate branch outputs still fit the existing
consumer. A route, binding, review policy, or pinned operation, logic definition,
child release, or extension change can require behavioral review with compatible IO.
A certified type that is added, removed or replaced is reported as
`certified_type_changed` at `/workflow/certified_type` and requires review.

`validateReleaseLock(rawLock, pinnedContract)` checks the exact manifest,
including operation digests. Pass `{ generatorVersion }` as the third argument
to require a particular generator version. Comparison and lock validation
are offline and leave the lock intact.

## Author and consume pinned custom logic

Workflow schema 4 uses bundle, release contract, and generated lock format 2.
`validateLogicDefinition(definition)` checks a definition's wire shape,
declared fields, references, and limits. `validateFrozenLogic(frozen)` also
verifies its canonical SHA-256 digest. Both preserve explicit and omitted field
defaults in the definition. `parseWorkflowBundle(rawJson)` reads portable
bundles, and release and lock validation check transitive logic, child release,
and extension pins. Authorization, evaluation, and case qualification run in
Studio.

```ts
const draft = await client.saveLogicDefinition(definition.id, {
  revision: 0,
  visibility: "private",
  workflow_id: workflowId,
  definition,
  case_reasons: {},
});
const revision = { revision: draft.revision, digest: draft.digest };
const report = await client.testLogicDefinition(draft.id, revision);

if (report.passed && report.analysis.status === "proven") {
  const frozen = await client.publishLogicDefinition(draft.id, revision);
  // Attach frozen to the workflow and save the revision before publishing it.
}
```

Use `getLogicVersion`, `logicVersions`, and `logicUsage` to inspect immutable
versions and their authorized use. A version upgrade changes that caller's node
pin and definition map. Use `importBundle` to stage a v2 bundle, then
`qualifyLogicImport(draft, acknowledgements)` to qualify its imported definitions
before publishing the workflow. A lost mutation acknowledgement leaves the
outcome unknown. Read the saved draft or frozen versions to reconcile the
original revision and digest.

A bound handle's `trace()` can read retained logic receipts even when their
evaluator is unavailable. `getChildren()` lists isolated child runs against the
parent's exact child release pins. Read each child by its run ID to observe
its result, event feed, or independent review. For an uncertain local service
write, use `inspectServiceIntent(runId, nodeId)` and, when confirmed,
`reconcileServiceIntent(runId, nodeId)` with the original run and node IDs.

Each logic definition is limited to 256 KiB of canonical JSON, 512 expression
nodes, depth 16, 50 table rows, and 100 cases. V2 bundles and release contracts
are limited to 8 MiB, and generated locks to 256 KiB.

## Exercise consumer failure handling

Use `createSimulationTransport(steps)` with a test-owned `Client` to script
expected API calls. A response factory can record synthetic admission before
an `after_dispatch_timeout` or `malformed_acknowledgement` hides the response.
`before_dispatch_timeout` leaves the scripted operation undispatched.
`disconnect`, `review_expired`, and `operation_unavailable` cover reconnect
and bounded refusal paths. Use `simulationResponse(rawJson, status)` for
fixture replies and `simulation.assertComplete()` to verify the expected
calls were consumed. The script runs entirely in memory.

## Resume the run event feed

Call `client.getRunEvents(runId, { cursor, limit })` for a metadata-only page,
or `client.eventPages(runId, { cursor, limit, maxPages })` to read consecutive
pages within a finite bound. A generated workflow handle exposes the same
reads as `getEvents(options)` and `eventPages(options)`, with its pinned
release checked on each page. Pass an `AbortSignal` to stop the read locally.

Persist `next_cursor` with the effects of processing the entire page. Use
stable event IDs to deduplicate effects when a page is replayed. An empty page
returns the current boundary. Stop when `has_more` is false and save the cursor
for the next read. A `cursor_expired` response carries HTTP 410. Read the
current run snapshot and explicitly restart from the earliest retained events
by omitting the cursor.

Use `simulateEventDelivery(page, { fault })` in tests to duplicate the first
event, reorder the first two, or interrupt delivery after the first event.
The available faults are `duplicate`, `out_of_order`, and `disconnect`.

## Add optional operational tracing

Pass `{ instrumentation: callback }` as the second argument to `new Client`.
The callback receives the operation, status, bounded duration, and applicable
run, release, or step IDs. A thrown exception or rejected promise leaves the
original SDK operation unchanged. To use your own OpenTelemetry tracer, pass
`{ instrumentation: createOpenTelemetryInstrumentation(tracer) }`. The
adapter records operational spans separately from Studio's evidence receipts.

## Review and observe runs

`submitRun` durably admits a run. `getRun` and its existing alias `inspect`
read a snapshot. `watchRun(runId, options)` yields changed snapshots until
`awaiting_review`, `completed`, `blocked`, or `rejected`. Defaults are a
30,000 ms budget, a 200 ms polling interval, and 150 polls. Pass an
`AbortSignal` as `options.signal` to stop local observation.
`waitForRun(runId, timeoutMs, intervalMs)` returns a settled snapshot and
retains the positional arguments from 0.4.1. `StudioWaitTimeout.runId` and
`StudioObservationAborted.runId` preserve the admitted run identifier.
Studio continues processing admitted work when local observation stops.

Use `getEvidence` for a single verified receipt and `traceEvidence(runId,
receiptId, options)` for bounded lineage in that run and release. The
trace defaults to depth 8 and 64 receipts, supports at most depth 32 and 256
receipts, and reports truncation and cycle locations. Its options accept an
`AbortSignal` to stop observation.

`signInFixture(accessCode)` uses a synthetic code from the active Studio
process. An independent reviewer calls `reviews()`, `getReview(reviewId)`,
and `decideReview(reviewId, request)`. The request carries the exact packet
digest, a reason, and an idempotency key. The runtime checks the evidence
and permissions before continuing after approval.

`StudioRequestError` exposes `code`, `outcome`, `statusCode`, and, when
available, `requestKey`, `nodeId`, and `field`. Outcomes are `read_only`,
`not_sent`, `rejected`, and `unknown`. On an unknown write, inspect the
existing run or decision first. If replay is needed, use the same release,
inputs, and key for a run, or the same packet, decision body, and key for a
review. SDK diagnostics use bounded messages and identifiers.

The SDK uses a fixed list of refusal codes and the caller's recovery flag to
classify the outcome. On a send without the flag, a refusal on that list, such
as `release_inactive`, reports `rejected`. A `rejected` outcome means nothing
was recorded only when that call was the first use of its key. The SDK cannot
tell whether a key was used before and relies on the caller to mark a recovery.
Refusals that already leave admission uncertain, such as
`certified_type_unavailable`, still report `unknown`. A refused recovery
reports `unknown` and preserves the refusal's code, status, and message. A
recovery with `idempotency_conflict` stays unknown because the key is already
held by another request, caller or child call, and the intended submission
remains unresolved.

After a lost answer, inspect run history. If you still need to recover the
admission, resend the saved release, inputs, and key.

```ts
const admitted = await client.submitRun(releaseId, inputs, requestKey, { recovery: true });
```

For a bound workflow, call `workflow.submit(inputs, { requestKey, recovery: true })`.
If recovery reports `unknown`, keep the key, avoid starting a fresh request,
and check run history or retry the same submission later.

For a decision or a Finance write, when a recovery reports `unknown`, act on
the refusal's code and read the review or the case to learn what happened.
Do not keep retrying a refusal that cannot clear.

An exported worker whose request is refused for a reason that never clears
reports unknown on every replay, and the worker has no command to give up its
key.

The human-review consumer starters resend a kept key without the recovery flag,
so a refused resend reads as definite.

There is no call that looks up what happened to a key.

## Compatibility and migration from 0.4.1

| Capability | TypeScript 0.5 | Python 0.5 |
| --- | --- | --- |
| Session | `new Client(transport)`, then `await client.connect()` | `Client(transport)`, `Client.loopback`, or async equivalents |
| Author, validate, and publish | `save`, `validate`, `publish`, `registerConnector`, `approveFixture` | `save`, `validate`, `publish`, `register_connector`, `approve` |
| Import and export bundles | `previewImport`, `importBundle`, `exportBundle` | `preview_import`, `import_bundle`, `export_bundle` |
| Run and observe | `submitRun`, `getRun`, `waitForRun`, `watchRun` | `submit_run`, `get_run`, `wait_for_run`, `watch_run` |
| Evidence and review | `getEvidence`, `traceEvidence`, `getReview`, `decideReview` | `get_evidence`, `trace_evidence`, `get_review`, `decide_review` |
| Offline authoring | Use the Python CLI to validate and generate workflow-specific TypeScript types | Local models, validation, codegen, diff, and CLI |

Existing `run`, `inspect`, `evidence`, and injected transports remain
supported. `run` is the existing synchronous-execution endpoint, with an
asynchronous JavaScript return value. 0.5 adds managed loopback, structured
errors, watch, trace, and content digest verification for review packets,
receipt payloads, and exported bundles. Migrate message matching to
`code` and `outcome`.

The supplied loopback transport exposes the original response JSON text to
preserve Python's distinction between integer tokens and floating-point
tokens such as `1.0` when verifying digests. If you inject a transport,
expose the original response via `text()` for that behavior. A legacy
`json()`-only transport may reject otherwise valid responses when parsing
discards a floating-point token. Use Node 24 for the qualified offline
examples and float token checks. Digests verify the review packet, receipt
payload, or bundle content. Receipt metadata and lineage checks use response
shape, identity, and traversal constraints.

Workflow schemas v1 and v2 remain supported, and v3 adds a single independent
review step. Use matching 0.5 Studio for the new features. For scaffold and
offline rehearsal, install the Python SDK with its matching optional
`eva-workflow-dev` runtime and use `eva-workflow init` and `eva-workflow test`.

## Synthetic ACR business workspace (0.9)

The optional Finance case API coordinates versioned synthetic dossiers, current
case generations, independent review eligibility and verified local dispositions.
It is separate from immutable generated workflow clients. Use a generated client
for `finance-acr-business-v1` to validate/submit `{generation, dossier}` and inspect
its run; use `FinanceClient` with the same signed-in client for case updates,
consumption, assignment and downstream event simulation. Persist each mutation's
request key and exact body before dispatch; uncertainty requires explicit identical
replay. Reads never submit or reconcile automatically.

The earlier `finance-acr-review` contract remains supported separately. An expanded
business workspace is an explicit new workspace, not a breaking adoption into the
legacy Desk database. Demonstration policy and roles are fictional. No Springboard
write-back or SAP posting is performed. Final posting remains Springboard-owned.

Finance responses validate nested wire fields and bounds. Consuming a claim also
performs read-only validation against its immutable release, completed run and exact
approved review. If acknowledgement or post-write validation fails, keep the write
unknown and retain its original key; a later read failure does not undo acceptance.
