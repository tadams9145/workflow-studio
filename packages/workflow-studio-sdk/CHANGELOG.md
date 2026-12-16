# Changelog

## 0.9.0 · Synthetic ACR business coordination

- Add Python and TypeScript FinanceClient case coordination APIs, scoped to an
  existing explicit Studio session, with original request keys and bounded errors.
- Add runtime-owned case generations, deterministic business operations and exact
  local disposition claims for the separately versioned ACR business workflow.
- Preserve existing generated workflow APIs and legacy Finance contracts. Richer
  business input/output requires a separate explicit workspace, not an implicit
  breaking adoption.
- All rules, fixture roles and downstream statuses remain synthetic; no live
  connectors, enterprise identity, Springboard write-back or SAP posting.

## 0.8.1 · Finance consumer and validation parity

- Preserve parsed JSON numeric tokens when the TypeScript release-bound client
  validates and snapshots inputs. Integer fields reject float/exponent wire tokens
  consistently with Python and Studio, including nested fields and array values.
  Ordinary JavaScript integer values remain supported; the public API is unchanged.
- The local developer runtime includes New workflow and typed input/example
  authoring. The synthetic Finance Desk consumes an immutable ACR review release
  with durable intent, independent review, event recovery and local dispositions.
- Python SDK, TypeScript client and developer runtime stay version-aligned. Previous
  0.8.0 artifacts are preserved; fresh generated consumer artifacts record 0.8.1.

## 0.8.0 · Retained run events and optional tracing

- Read strict event pages from synchronous, asynchronous, and release-bound
  clients. Bounded iterators detect gaps and repeated IDs. Cursor expiry
  requires an explicit snapshot and restart from retained history.
- Simulate duplicate, reordered, and interrupted delivery without a connection.
- Opt into metadata-only operational instrumentation or use the adapter with an
  application-owned OpenTelemetry tracer. Callback failures preserve business
  outcomes and execution evidence.

## 0.7.0 · Compatibility checks and offline rehearsal

- Compare immutable release contracts with directional wire checks and separate
  behavioral review, and verify exact consumer locks before adopting a candidate.
- Report offline SDK/runtime readiness and optionally check a chosen loopback
  Studio's read capabilities and release digest within one deadline.
- Rehearse malformed acknowledgements, pre/post-dispatch timeouts, expired review,
  unavailable operations and different result branches in disposable workspaces.

## 0.6.0 · Immutable release integration

- Read and verify the published release contract with the synchronous or async client.
- Generate standalone Python and TypeScript clients with pinned manifests, named
  wire types, and branch-specific runtime validation.
- Submit with an explicit replay key and reopen an existing run for validated
  inspection, settled outcomes, and bounded evidence. Approved outcomes verify the
  recorded review decision.
- Inspect an existing run with explicit loopback configuration and export redacted
  diagnostics. Existing generic clients and bundle generation remain available.

## 0.5.0 · Managed local development

- Adds managed loopback transport, asynchronous client, structured request errors,
  bounded observation, evidence traversal, type generation, and offline starter commands.

## 0.4.1 · Independent pilot SDK corrections

- Completed review responses must pair an approved decision with an approved result.
- Decisions are validated and snapshotted before transport. Caller mutation cannot
  change the body used to verify the response or the retained explicit replay key.
- TypeScript rejects array-valued review states/actions and decision timestamps
  without a timezone, matching the declared Python review contract.
- Existing v1/v2 definitions, receipts and bundles retain their stored digests.
  There is no new wire schema or database migration in this patch.

## 0.4.0 · Human review and durable continuation

- Schema v3 adds one independent review step bound to an immutable proposal.
- Adds typed packet listing, inspection and explicit approve/reject decisions.
- Polling stops at awaiting review and rejection as well as completion/blockage.
- Synthetic fixture identities demonstrate reviewer permissions and prevent
  self-approval. Permission and freshness checks remain runtime responsibilities.
- Python recomputes packet and receipt hashes; TypeScript validates the declared
  shapes and bindings and relies on the trusted service for hash verification.
- Upgrade strict 0.3 clients before enabling review workflows. The 0.4 client reads
  prior workflows and runs. Database downgrades after v3 review use are unsupported.

## 0.3.0 · Durable local execution

- Adds explicit-key `submit_run`, bounded `wait_for_run` and `StudioWaitTimeout`.
- Adds queued/recovering states and readable execution metadata to typed views.
- Keeps synchronous run methods and existing v1/v2 workflow bundles unchanged.
- Requires the matching 0.3 service for durable submission. Upgrade clients before
  consuming durable run history; strict 0.2 clients do not accept the new states.
- Local recovery uses native LangGraph checkpoints and trusted receipt reconciliation.
  Human approval, cancellation, distributed workers and live connectors remain deferred.

## 0.2.0 · Developer foundation

- First installable SDK; preserves the first Studio client's dictionary methods and
  the `workflow_studio_server.sdk` compatibility import in the Studio checkout.
- Shared closed authoring contracts and validator; v1 remains readable/executable.
- V2 bounded nested/optional/nullable schemas, enums, dates and decimal strings.
- Data-only connector batches, immutable operation IDs, portable bundle validation,
  conservative compatibility checks, and offline authoring CLI.
- Typed run/evidence methods and explicit replay keys on uncertain responses.

Developer preview. No production compatibility promise, enterprise identity, live
provider adapter, external action or autonomous client retry. Durable pause/resume
is qualified only for the synthetic local runtime.
