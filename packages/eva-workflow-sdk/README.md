# EVA Workflow SDK 0.10.0

Developer preview for synthetic EVA workflows. The Python 3.12 core depends on
Pydantic. It provides local authoring, validation, type generation, bundle
comparison, and SDK clients. Execution uses the separate local Studio runtime
or an explicitly injected Studio transport. The SDK uses no ambient
credentials or default external endpoint.

## Install and start

Install the supplied SDK wheel into a Python 3.12 environment. For local
execution, install the matching `eva-workflow-dev` wheel and its dependencies
from your offline package source. The SDK's `dev` extra selects that same
version when the optional package is available to the installer.

```sh
eva-workflow init quote-review --template human-review
cd quote-review
eva-workflow doctor
eva-workflow validate workflow.bundle.json
eva-workflow test
eva-workflow dev --port 8788
```

`init` writes a starter to a new or empty directory. It includes a workflow
bundle, synthetic fixtures, an offline review suite, and Python and
TypeScript consumers. `doctor` reports core, runtime, and UI readiness.
`test` uses a disposable in-process runtime without a listener. The starter
rehearses approval, rejection, stale evidence, restart, and explicit replay
after a lost decision response. `dev` serves a foreground workspace at
`127.0.0.1` until Ctrl-C. It imports the starter bundle as a draft and uses a
temporary database by default. `--bundle` selects another draft to import,
`--database` selects a new persistent database path, and `--ui-directory`
selects a separate compatible UI build.

| Command | Purpose |
| --- | --- |
| `validate BUNDLE` | Verify the complete bundle and its digest locally |
| `pack CONTENT NEW_BUNDLE` | Validate a JSON object with workflow, operations, and tests, then write a new digest-bearing bundle |
| `compare BEFORE_OPERATION AFTER_OPERATION` | Check operation compatibility conservatively. Breaking changes return exit code 2 |
| `generate-types BUNDLE --language python\|typescript [--output NEW_FILE]` | Generate workflow-specific contracts from the verified bundle |
| `generate-client CONTRACT --language python\|typescript --output NEW_FILE` | Generate a standalone client pinned to a published release |
| `inspect RUN_ID --origin ORIGIN --access-code-stdin` | Read a run with explicit fixture identity. Add `--json` or `--diagnostics NEW_FILE` for redacted output |
| `diff BEFORE_BUNDLE AFTER_BUNDLE [--json]` | Describe changed workflows, contracts, review policies, and other bundle content |
| `test [BUNDLE] [--review-cases SUITE]` | Rehearse cases with the optional runtime. Defaults to `workflow.bundle.json` and its sibling `review-cases.json` when present |

Use `WorkflowBundle.build(workflow, operations, tests)` to create a portable
bundle and `WorkflowBundle.load(data)` to validate an existing one. Public
authoring models include `Workflow`, `Node`, `Edge`, `Binding`, `Operation`,
`FieldSpec`, `FixtureCase`, and `Scenario`. `generate_types(bundle, language)`
and `compare_workflows(before, after)` are also available as Python functions.
Use `ConnectorPack` to register a batch of data-only synthetic operations.
Imported operations start as drafts. An author explicitly approves fixture
contracts before publishing. Changes to an existing operation contract need
a new versioned ID.

## Submit, observe, and review

With a foreground Studio and a published release, use the SDK-owned loopback
transport or keep an existing injected transport.

```python
from eva_workflow_sdk import Client, StudioRequestError

request_key = "quote-submit-001"  # Persist with release_id and inputs before submitting.
inputs = {"request_id": "REQ-001"}
with Client.loopback("http://127.0.0.1:8788") as studio:
    try:
        admitted = studio.submit_run(release_id, inputs, key=request_key)
    except StudioRequestError as error:
        if error.outcome == "unknown":
            # Inspect Studio history and retain error.request_key for explicit replay.
            pass
        raise

    run = studio.wait_for_run(admitted.id, timeout=30)
    if run.result:
        trace = studio.trace_evidence(run.id, run.result.receipt_id)
```

`Client(transport)` opens a session on an injected synchronous transport.
The caller owns its cookies, timeouts, and lifetime. `Client.loopback(origin)`
owns its transport and closes it on context exit. You can also use
`LoopbackTransport(origin)` directly. SDK requests forbid redirects and
automatic retries.

`submit_run` returns durable admission. `get_run` reads one snapshot and
`watch_run` yields changed snapshots until `awaiting_review`, `completed`,
`blocked`, or `rejected`. Defaults are a 30-second observation budget,
0.2-second polling interval, and at most 150 polls. `wait_for_run` returns the
settled snapshot. On timeout, `StudioWaitTimeout.run_id` identifies the
accepted run. A synchronous transport call still has its own timeout.
`trace_evidence` follows verified receipts within the same run and release.
It defaults to depth 8 and 64 receipts, supports at most depth 32 and 256
receipts, and reports truncation and cycle locations.

Use `AsyncClient.loopback(origin)` or `AsyncClient.connect(transport)` for
the same calls with `await`, and `async for` for `watch_run`. The async
client offloads the synchronous transport and serializes session requests.
Use `async with` or `await client.aclose()` to close it. Cancellation stops
local observation. If cancellation interrupts an in-flight write, the
transport may still finish. The cancellation carries a `request_key` when
one was available for that dispatched call. Inspect the saved run or
decision before replaying. Studio continues processing admitted work.

Use `sign_in_fixture(access_code)` with a synthetic code from the active
Studio process. Reviewers use `reviews()`, `get_review(review_id)`, and
`decide_review(review_id, DecisionRequest(...))`. Decisions require the exact
packet digest, a reason, and an idempotency key. The reviewer must be
independent of the submitter. Approval continues the run only while its
evidence and permissions remain current.

`StudioRequestError` exposes `code`, `outcome`, `status_code`, and, when
available, `request_key`, `node_id`, and `field`. Outcomes are `read_only`,
`not_sent`, `rejected`, and `unknown`. Unknown writes include lost or
malformed acknowledgements. Retain the original release, inputs, and key
for a run, or the original packet, decision body, and key for a review.
Inspect existing records first and explicitly replay the identical write if
needed. Diagnostics use SDK-owned messages and bounded identifiers.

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

```python
admitted = studio.submit_run(release_id, inputs, key=request_key, recovery=True)
```

Use the same keyword argument with `await studio.submit_run(...)` or
`workflow.submit(inputs, request_key=request_key, recovery=True)`. If recovery
reports `unknown`, keep the key, avoid starting a fresh request, and check run
history or retry the same submission later.
Python's `run` and `start_run` require an explicit request key when
`recovery=True`.

For a decision or a Finance write, when a recovery reports `unknown`, act on
the refusal's code and read the review or the case to learn what happened.
Do not keep retrying a refusal that cannot clear.

An exported worker whose request is refused for a reason that never clears
reports unknown on every replay, and the worker has no command to give up its
key.

The human-review consumer starters resend a kept key without the recovery flag,
so a refused resend reads as definite.

There is no call that looks up what happened to a key.

## Pin a client to a published release

Use `studio.get_release_contract(release_id)` to read the immutable contract and
save `contract.dumps()` to `release-contract.json`. Generate a Python module:

```sh
eva-workflow generate-client release-contract.json --language python --output quote_workflow.py
```

The generated module embeds its source contract and exports its manifest,
`WorkflowInput`, `WorkflowOutput`, and `bind(client)`. A matching release can be
used through an injected or managed synchronous client:

```python
from quote_workflow import WorkflowInput, bind

workflow = bind(studio)
inputs: WorkflowInput = {"request_id": "REQ-001"}
# Persist the exact release, inputs, and request key before submitting.
run = workflow.submit(inputs, request_key="quote-submit-001")
# Persist run.id when submission is acknowledged.
outcome = workflow.reopen(run.id).observe()
if outcome.state == "completed" and outcome.approved:
    fields = outcome.fields
    trace = run.trace()
```

Use the generated input fields for the selected release. The binding checks
inputs before dispatch and validates snapshots against the pinned release and
the recorded publish branch. `observe` returns a typed outcome for completed,
awaiting-review, rejected, and blocked runs. `approved` is true only for a
completed result backed by the matching recorded review decision. A completed
legacy result has `approved=False`. Use `inspect()` for a single validated
snapshot and `trace()` for bounded receipt lineage. Reopening and observation
only read Studio records.

For CLI inspection, pass the current local fixture access code on stdin with
`--access-code-stdin`. The report contains bounded IDs, statuses, reason codes,
receipt references, and next actions. The diagnostic file excludes input and
output fields, fixture access codes, and arbitrary service reason text.

## Check a candidate release offline

Keep the exported `consumer-lock.json` beside the release contract that generated
your module. Verify the existing pin, then compare a candidate contract:

```sh
eva-workflow check-lock consumer-lock.json release-contract.json
eva-workflow compare-releases release-contract.json candidate.json --lock consumer-lock.json
```

`compare-releases` emits a versioned JSON report with `status` and `changes`.
Each change contains `kind`, `code`, `path`, and `remediation`. Use the exit
code in CI:

| Exit | Meaning |
| --- | --- |
| 0 | Compatible wire changes and no detected behavior change |
| 1 | Invalid document, lock mismatch, or local I/O error |
| 2 | Breaking input or output change |
| 3 | Wire shapes remain compatible and behavior needs review |

An added optional input is compatible. A newly required input, removed output,
or undeclared output field breaks a closed consumer contract. Changes in routing,
bindings, operation content, or review policy require behavioral review. Keep
the original lock until an adoption decision is made. The commands leave both
contracts and the lock untouched.

`eva-workflow doctor` checks installed readiness without opening a connection.
Pass an explicit loopback origin to opt into a bounded capability and release
read. When the default session cannot read the release, pass the fixture code
on stdin with `--access-code-stdin`.

```sh
eva-workflow doctor --origin http://127.0.0.1:8788 --release RELEASE_ID --timeout 5
```

For disposable offline rehearsals, the human-review starter includes
`fault-cases.json` and `branch-workflow.bundle.json`. The former checks
application outcomes after ambiguous acknowledgements, expiry and unavailable
operations. The latter runs two different publish branches.

```sh
eva-workflow test workflow.bundle.json --review-cases fault-cases.json
eva-workflow test branch-workflow.bundle.json
```

## Read retained run events

Use `client.get_run_events(run_id, cursor=last_cursor)` to read a page, or
`client.event_pages(run_id, cursor=last_cursor, max_pages=10)` to read bounded
pages that are already available. `AsyncClient` offers the same methods.
A generated run handle exposes `get_events` and `event_pages` with release
identity checks. Omit the cursor to start with the earliest retained event.
Each page carries run and release identity, ordered events, and a
`next_cursor`. An empty page returns the last position.

Store a separate cursor for each consumer and run. In the generated project,
the transaction records event IDs, applies its local effects, and saves the
cursor after processing the full page. If processing stops mid-page, read the
page again from the previous cursor and use saved event IDs to suppress
duplicate effects. Events are ordered within a run.

HTTP 410 surfaces as `StudioRequestError.code == "cursor_expired"`. Read the
current run snapshot, explicitly reconcile application state, and restart
from the earliest retained events with no cursor. Retention can remove
history. Cursor expiry never submits another run. The local
`simulate_event_delivery(page, fault=...)` test helper can deliver a duplicate,
out-of-order events, or a simulated interruption without a connection.

## Enable optional operational tracing

Pass `instrumentation=callback` to `Client`, `Client.loopback`, or the
`AsyncClient` factories. It receives a frozen `InstrumentationEvent` for
durable submission, snapshot reads, event reads and evidence reads. The
metadata is limited to operation, status, bounded duration, and available
validated run, release and step IDs. Callback failures leave the SDK result
and request outcome intact.

```python
from eva_workflow_sdk import Client, create_opentelemetry_instrumentation

# tracer is configured and owned by the application.
with Client.loopback(origin, instrumentation=create_opentelemetry_instrumentation(tracer)) as studio:
    page = studio.get_run_events(run_id)
```

The adapter uses the caller's tracer. The SDK configures no provider or
exporter and requires no OpenTelemetry dependency. Evidence is available
through the separate receipt APIs.

## Compatibility and migration from 0.4.1

| Capability | Python 0.5 | TypeScript 0.5 |
| --- | --- | --- |
| Open a session | `Client(transport)`, `Client.loopback`, or async equivalents | `new Client(transport)`, then `await client.connect()` |
| Author, validate, and publish | `save`, `validate`, `publish`, `register_connector`, `approve` | `save`, `validate`, `publish`, `registerConnector`, `approveFixture` |
| Import and export bundles | `preview_import`, `import_bundle`, `export_bundle` | `previewImport`, `importBundle`, `exportBundle` |
| Run and observe | `submit_run`, `get_run`, `wait_for_run`, `watch_run` | `submitRun`, `getRun`, `waitForRun`, `watchRun` |
| Evidence and review | `get_evidence`, `trace_evidence`, `get_review`, `decide_review` | `getEvidence`, `traceEvidence`, `getReview`, `decideReview` |
| Offline authoring and CLI | Local models, validation, codegen, diff, and CLI | Type declarations and SDK calls to Studio for authoritative validation |

Existing synchronous `run` and `start_run` remain available. Python
authoring responses gain `TypedDict` annotations and retain dictionary
access. Existing injected transports remain supported. 0.5 adds structured
errors, managed loopback, async calls, watch, and trace. Migrate any error
message matching to `code` and `outcome`. Pin matching 0.5 packages and Studio
for the new features.

The bundle wire format is unchanged. Workflow schemas v1 and v2 remain
supported and v3 adds a single independent review step. Bundle, review
packet, and receipt hashes check content consistency. Identity and
execution remain synthetic and local.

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

```python
from eva_workflow_sdk import FinanceClient
finance = FinanceClient(studio)
# Register/update source intent explicitly; never as a side effect of inspection.
case = finance.update_case("ACR-5101", dossier, expected_generation=0,
                           request_key="source-intent-001")
run = workflow.submit({"generation": case["generation"], "dossier": case["dossier"]},
                      request_key="assessment-intent-001")
# After independent approval and completion:
claim = finance.consume(run.id, request_key="consume-intent-001")
# Later reads preserve the accepted run and do not submit it again:
case = finance.case("ACR-5101")
saved_run = workflow.reopen(run.id).inspect()
```

`finance.events(acr_id, cursor=..., limit=40)` reads bounded retained simulation
events. On `finance_cursor_expired`, inspect the case snapshot and explicitly
reconcile application state before restarting without a cursor. Neither request
repeats a source update or assessment. A historical claim may return `current=False`.

Finance responses validate nested wire fields and bounds. Consuming a claim also
performs read-only validation against its immutable release, completed run and exact
approved review. If acknowledgement or post-write validation fails, keep the write
unknown and retain its original key; a later read failure does not undo acceptance.

## Pinned custom logic

Schema-4 workflows support a `logic` node with an immutable `LogicPin`. Include
each used `FrozenLogic` in the workflow's `logic_definitions` map under its
digest. SDK validation resolves the node's bindings against its declared
input and output fields. An all-logic workflow can use an empty operations
list. Portable bundles, release contracts, and generated locks use version 2
for these workflows. SDK builds can read both formats.

`validate_definition_shape(definition)` and `definition_digest(definition)`
are local, data-only checks. The digest covers the exact definition JSON,
including explicitly supplied field defaults. The matching runtime evaluates
definitions and qualifies published versions. It owns the workspace and review
authorization checks.

Use the same methods on `Client` or `AsyncClient`. Save a draft with
`save_logic_definition`, then pass the returned revision and digest to
`test_logic_definition` and `publish_logic_definition`. Select a published
version explicitly when building a workflow. `logic_versions` and `logic_usage`
read the versions and workflow pointers visible to the current identity.
After importing a version-2 bundle, qualify staged definitions with
`qualify_logic_import` before publishing the workflow.

Generate the Python or TypeScript consumer from the published release contract
with `eva-workflow generate-client`. A bound client validates the pinned
workflow's inputs and published results. Its receipt trace verifies the
definition pin, evaluator identity, and declared outputs. A release referencing
a retired evaluator remains readable. `eva-workflow doctor` reports available
logic semantics and can check them against a selected release on a running
local Studio.

Version-2 bundles and release contracts are limited to 8 MiB of canonical JSON,
with at most 20 pinned definitions, each up to 256 KiB. Logic invocation inputs
and outputs are limited to 16,000 encoded bytes. The bounded profile permits
up to 12 inputs, outputs, or derived fields, 50 decision rows, and 100 cases.

A schema-4 workflow can also pin a child release or a local extension. Child
calls bind to the embedded child's input schema and its common publish schema.
The generated lock records every nested child release, logic definition, and
extension. Submit child graphs through the durable run API. Use
`RunHandle.get_children()` to find the isolated child runs that are waiting for
review or have settled. Child graphs allow three levels of calls and 60
expanded nodes.

Local extensions declare their exact input, output, effect, permission, and
resource limits. The SDK checks declaration shapes and pins. The local runtime
enforces the bounded Wasm arithmetic profile and records intent and
reconciliation for the synthetic ledger adapter.

Use `preview_logic_source` for CSV, JSON table, or spreadsheet formula mappings.
`propose_logic` returns a candidate from the deterministic offline provider.
Both methods check that the response matches the submitted source and preserves
existing cases. Use `test_logic_proposal` to rehearse a candidate before saving.
For a write interrupted after dispatch, `inspect_service_intent` reads the
original synthetic ledger intent and `reconcile_service_intent` records the
adapter's answer.

Offline doctor checks whether the local runtime exposes child calls, proposal
tools, and the synthetic ledger. It checks the local PATH for Node availability
when reporting Wasm execution readiness. With `--origin`, live doctor uses the
selected server's advertised capabilities. Node is optional for contract
loading, inspection, and type generation.
