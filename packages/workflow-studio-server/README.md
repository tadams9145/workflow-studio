# Workflow Studio server 1.0.0

Optional synthetic runtime for `workflow-studio test` and `workflow-studio dev`.
The wheel includes Studio and its locally built UI. The lightweight
`workflow-studio-sdk` remains independently installable without this package.

Install the matching local wheels with your approved offline dependency cache.
Then run `workflow-studio init my-workflow`, change to that directory, and run
`workflow-studio doctor` and `workflow-studio test`.

`workflow-studio dev --port 8822` starts a foreground Studio on `127.0.0.1`
with a temporary database. Ctrl-C stops it. Supply `--database new.sqlite` to
retain a fresh workspace; the starter command refuses existing database files.
The runtime prints process-local synthetic identity codes. Do not put these
codes into source control. Approvals remain explicit and independently authorized.

All connector operations use synthetic fixtures. This does not provide production
authentication, live cloud integrations, distributed workers or Windows support.
The qualified environment is Python 3.12 on macOS. No network is used by the test
command; dev serves only the explicit loopback port. Remote tracing export is disabled; SDK instrumentation is opt-in.

Maintainers build this distribution from the repository's `workflow_studio_server` sources and
an isolated UI build with `scripts/build_sdk.py`. The staged source distribution
contains those sources and the UI and can be rebuilt independently. Do not build
this metadata-only directory directly.

The 0.6 runtime also serves immutable published release contracts and complete
Python/TypeScript integration projects. Studio’s integration workbench uses
these read-only exports. Generated workers persist application intent and run
IDs separately, pause for independent review, and deduplicate their example
result writes. Run inspection and direct links never resubmit execution.

Version 0.7 adds authenticated capability discovery, deterministic failure
rehearsals and a typed OpenAPI schema audit. The bundled `/api-docs/index.html`
reference is searchable without a network connection and includes the exact
OpenAPI JSON and completeness audit. Studio links to the same local reference.
Maintainers first build into a new UI directory, generate its `api-docs` with
`scripts/build_api_docs.py --output UI_DIRECTORY/api-docs`, and then package it.
Packaging rejects documentation drift. Doctor live checks are explicitly opted
into and read-only; they never start this runtime or discover identity codes.

Version 0.8 persists metadata-only run events in the same transaction as their
execution/review transitions. Each run retains the latest 1000 events with stable
IDs, per-run sequence and an opaque workspace/run-scoped resume cursor. Cursor
expiry is explicit (HTTP410); clients must read the snapshot and deliberately
restart at retained events. Historical runs expose a marked reconciled snapshot,
not invented history. Event reads require the same server-owned read permission
and team scope as run inspection. No webhook sender or distributed worker exists.

The optional SDK OpenTelemetry adapter accepts a caller-owned tracer. It does not
import or configure an exporter/provider, capture payloads or create evidence
receipts. Callback failures do not repeat or approve execution.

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

## Local logic execution

The runtime accepts workflow schema 4 and release contract 2 alongside earlier formats. Publishing checks the exact saved definition, expected cases, unique-match analysis and immutable pins. A retired evaluator prevents fresh computation while previously committed results, failed calculations and review packets remain inspectable. Authors can create reusable pure rules and preview a bounded source import. A workflow does not embed another workflow and has no extension blocks, and the runtime starts no child process. All dependencies and data in the rehearsal are local.
