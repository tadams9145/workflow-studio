# Workflow Studio engineering instructions

Use this file for work anywhere in this repository. See [CONTRIBUTING.md](CONTRIBUTING.md) for implementation recipes and [README.md](README.md) for the supported toolchain. Follow the task's authorization and preserve the user's existing changes.

## Start with the task

1. Check the current branch, commit, working tree and relevant diff. For an initial VM handoff compare the supplied revision with HEAD. Resolve mismatches without discarding local work.
2. Identify the user-visible outcome and the corresponding test. Read [architecture](docs/ARCHITECTURE.md) and the relevant implementation before changing behavior. Prefer existing patterns and the smallest coherent change.
3. Use `make help` and `make doctor`. On a new checkout run `make setup` and `make build`. Use approved package sources. Setup can download dependencies. Reading code requires no installation.
4. Keep local work on synthetic inputs. For the first VM run use `make test-integration` and the [verification instructions](docs/TESTING.md). For a routine edit choose checks that exercise the change.
5. Preserve the assigned base. Avoid history rewrites, resets, blanket staging and cleanup of files or services owned by others.

## Where to work

| Concern | Primary sources | Verify with |
|---|---|---|
| Studio screens and accessibility | [UI](studio-ui/src), [design](DESIGN.md), [UX contract](UX-CONTRACT.md) | [UI tests](studio-ui/tests), keyboard and relevant browser journeys |
| HTTP, sessions, permission checks | [API](packages/workflow-studio-server/src/workflow_studio_server/api.py), [identity and roles](packages/workflow-studio-server/src/workflow_studio_server/roles.py) | [Studio tests](studio_tests), including refusals |
| Releases, execution and recovery | [Runtime](packages/workflow-studio-server/src/workflow_studio_server/runtime.py), [graph](packages/workflow-studio-server/src/workflow_studio_server/graph.py), [store](packages/workflow-studio-server/src/workflow_studio_server/store) | Restart, replay, concurrent writers and [storage contracts](storage_tests) |
| Workflow types and evidence | [Packs](packages/workflow-studio-server/src/workflow_studio_server/packs), [type kit](docs/type-kit/README.md), [pricing](packages/workflow-studio-server/src/workflow_studio_server/pricing_v2) | Example cases, approval, return and stale evidence |
| External reads and models | [Broker](packages/workflow-studio-server/src/workflow_studio_server/broker), [synthetic fixtures](packages/workflow-studio-synthetic) | Controlled responses, refusal, timeout and source-unavailable tests |
| Public clients and templates | [Python SDK](packages/workflow-studio-sdk), [TypeScript client](packages/workflow-studio-client) | `make test-sdk` and affected installed consumers |
| Finance Desk | [Application](apps/finance-review-desk), [examples](examples/finance_review), [consumer tests](tests) | Both relevant UI and packaged consumer checks |
| Azure and delivery | [Platform](deploy/platform), [pipeline](pipelines/README.md), [deployment tests](deploy/tests) | `make azure-validate` and `make test-integration` |

## Product rules to preserve

- Builder and Python can inspect the same draft. Only its owning surface edits it. Follow [ownership rules](docs/reference/workflow-authoring-ownership.md) for older drafts.
- A submitted version freezes its definition and evidence. Activation needs an independent release owner. Editing a draft must leave earlier releases unchanged.
- Accepted work stays bound to its release and exact type version. Preserve historical approval readback through supported upgrades.
- The server enforces role, scope and content visibility on every applicable read and write. UI controls communicate those decisions. Verify refusal paths directly.
- A submitter cannot decide their own request. Keep source facts, rule findings and model-proposed text distinct. A recommendation never substitutes for a human decision.
- Before deciding, verify the current packet and source freshness. A return records a reason and saves no approved result. Approval exposes only the reviewed fields allowed by the release.
- Recover uncertain submissions with their original request key and inputs. Check the binding before trusting a returned run. Consumers must suppress duplicate effects.
- Preserve checkpoint ordering, durable recovery, single-writer authority, audit continuity and retention. Keep each database with its corresponding anchor journal. Never repair a failed check by discarding history.
- Keep synthetic fixtures and live adapters separated. Route source and model calls through approved broker interfaces. Keep credentials and business content out of telemetry.

## Change and verify

- Add a focused regression that fails for the original problem. Check the intended behavior, invalid inputs and recovery when relevant. Run the narrowest useful checks while iterating.
- Follow existing Python types, strict TypeScript and accessible component conventions. Keep public wire formats compatible or version them explicitly. Coordinate both SDKs, examples and guides.
- Change the authoritative schema, pack or generator first. Follow the [generated file workflow](CONTRIBUTING.md#generated-files). Never hand-edit generated clients, parity tables, packaged pages or test evidence to make a check pass.
- Keep dependency manifests and lockfiles synchronized. Avoid incidental upgrades. Review new dependencies, licenses and packaging impact.
- Use `make check` and the [testing matrix](docs/TESTING.md). The default Python suite runs with a network and child-process guard. Use dedicated scripts for browsers, packaging and PostgreSQL.
- A shallow clone is sufficient for local checks. Release qualification has additional prerequisites. Do not loosen thresholds, suppress tests or invent historical inputs.
- Use `make dev` for a disposable local workspace or `make demo` for the [presentation](docs/DEMO.md). Both print temporary codes. Never copy those codes into logs, screenshots or reports.
- Use unused loopback ports, isolated test workspaces and headless browser contexts. Stop only the processes you own and verify port closure.

## Access and delivery

Read [configuration](docs/CONFIGURATION.md), [security](docs/SECURITY.md) and the [Azure sequence](docs/AZURE-SETUP.md) before service work. For the company network review the `vm` plan. Reconcile resource ownership before any change.

Keep private inventory, tenant settings, keys, tokens, database files, identities, raw logs and real business data out of Git and chat. Do not retrieve private environment files for local examples. Use approved external configuration.

A local assignment does not authorize a push, pipeline execution, publication, deployment, access change, paid service or live integration. Obtain authorization for the specific action and environment. Confirm automated triggers before a push.

## Finish

Review the diff and generated output, run `git diff --check`, and check the working tree. Report the behavior changed, affected files, tests run, failures or skipped checks and any resource deliberately left running. Identify local synthetic results, hosted observations and human acceptance separately. Do not claim deployment readiness on the strength of a local run.
