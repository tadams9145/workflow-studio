# Contributing to Workflow Studio

Follow [the checkout and build instructions](README.md) first. Read the [architecture](docs/ARCHITECTURE.md) and [shared engineering rules](AGENTS.md). For a small first change, follow the pricing walkthrough in [the demo](docs/DEMO.md), locate its approval and return checks in [the result tests](studio_tests/test_pricing_result_contract.py), and run that file locally.

## Everyday commands

Run these in the repository root. No target publishes, provisions, deploys or changes access. Setup uses the configured package sources.

| Command | What to expect |
|---|---|
| `make help` | List supported commands. |
| `make doctor` | Check Git, Python, uv, Node and npm. Report optional browser and Bicep availability. |
| `make setup` | Synchronize the repository virtual environment and reinstall UI dependencies from lockfiles. |
| `make build` | Replace generated UI output and rebuild the API reference and guides. |
| `make dev` | Build and serve a temporary workspace with local review fixtures on port 8787. |
| `make demo` | Build and serve the seeded presentation workspace on port 8788. |
| `make check` | Check lock consistency, Python style and types, UI types, links and generated definitions. |
| `make test` | Run the default Python suite with its offline test guard. |
| `make test-ui` | Run the Node UI tests. |
| `make test-sdk` | Compile the TypeScript client separately, compare the shipped files and run client and Python SDK tests. |
| `make test-integration` | Run focused platform and application tests and both pricing paths. |
| `make azure-validate` | Validate the two example plans and compile the Bicep templates offline. |
| `make verify` | Run the local build, checks, suites, template validation and keyboard journey. Requires setup, Bicep and Chromium. |

## Work locally

1. Inspect `git status --short --branch` and `git log -1 --oneline`. Confirm the intended base. For a new task, create a short-lived branch with `git switch -c feature/invoice-review-copy` or use the branch assigned to you. A shallow handoff clone may lack the comparison history for a pull request.
2. Reproduce the behavior with a synthetic example. Add a failing regression or record the failing user journey. Make a focused change and repeat that check.
3. Use the [testing matrix](docs/TESTING.md) for wider coverage. Record any pending browser, storage or hosted evidence separately.
4. Review `git diff`, `git diff --check` and `git status --short`. Stage only intended paths and review `git diff --cached` before committing. Keep generated evidence, tenant configuration, credentials and databases out of patches.
5. When sharing is authorized, confirm the remote, base branch and automatic triggers with the repository owner. Include the problem, behavior change, tests, limitations, migration or rollback requirements and any change in permissions in the pull request. Use only synthetic screenshots. Never assume the integration snapshot should merge into the default branch.

## Local workspaces

Use `make dev` or `make demo` in a private terminal. Override a busy port with `make demo PORT=8890`. Open the printed loopback origin in separate browser profiles for each role. Keep temporary codes in the terminal. Press Ctrl-C to stop and verify the port closes. Restarting these commands rebuilds the UI and creates a fresh database.

For UI iteration, run `cd studio-ui && npm run typecheck` from the root, then restart the integrated app to see the rebuilt UI. Vite alone serves on 5173 and proxies API calls to 8787. Use Studio's own origin for authenticated and write journeys.

For a retained synthetic workspace, use an approved private directory outside the repository, a stable external store key provider and the [configuration guide](docs/CONFIGURATION.md). With `WORKSPACE` set to that directory and `STUDIO_DATABASE_URL` unset, run this after building.

```bash
BROKER_MODEL_ADAPTER=scripted .venv/bin/python -m workflow_studio_server.server --review-fixtures \
  --ui-directory studio-ui/dist --port 8787 --database "$WORKSPACE/studio.sqlite"
```

Use the same command and key provider to reopen it. Keep the matching anchor journal beside the database. Never use two writers on the same files. The SDK's `workflow-studio dev --database` creates a new file and refuses an existing one.

## Common changes

| Task | Implementation path | Evidence to include |
|---|---|---|
| Add a screen | Start in [StudioShell](studio-ui/src/StudioShell.tsx) and [views](studio-ui/src/views). Use shared controls, [design tokens](DESIGN.md) and the [UX contract](UX-CONTRACT.md). | Keyboard focus, narrow layout, empty and error states, stale response after a role change. |
| Add an API endpoint | Trace a similar route from [api.py](packages/workflow-studio-server/src/workflow_studio_server/api.py) to its service. Validate the wire model, role, scope and content rights. Update callers and API docs. | Allowed and refused requests, error contract and retries for writes. |
| Add a workflow type | Follow the [type kit](docs/type-kit/README.md). Use the [invoice pack](packages/workflow-studio-server/src/workflow_studio_server/packs/invoice_discrepancy.py) for a scoped example. | Cases for each route, independent activation, exact approved fields and an empty result on return. |
| Change a rule | Start with the [bounded rule engine](packages/workflow-studio-server/src/workflow_studio_server/logic_engine.py) and the pack that pins the rule. Version changed behavior. | Boundary values, missing inputs, published rule approval and an older frozen version. |
| Add a source | Implement the [broker](packages/workflow-studio-server/src/workflow_studio_server/broker) contract and an isolated synthetic fixture. Define timeout, freshness and unavailable behavior. | Verify retries, refusal and budget accounting without live data. |
| Change storage | Review [migrations](packages/workflow-studio-server/src/workflow_studio_server/store/migrations) and both store implementations. Keep shipped migrations immutable. | Upgrade an old schema, repeat the migration, reopen a run and check writer takeover on disposable PostgreSQL. |
| Change an SDK | Update [Python](packages/workflow-studio-sdk) and [@workflow-studio/client](packages/workflow-studio-client) together where they share a contract. Inspect generated worker templates. | Parity cases and installed consumer behavior across affected versions. |
| Change infrastructure | Compare [platform templates](deploy/platform) with the [plan builder](pipelines/scripts/platform_plan.py), operator instructions and deployment tests. | Both offline plans, compiled parameters, scoped changes and any unverified tenant assumptions. |

## Generated files

Edit the owning source first. Run only the generators affected by your change and review the resulting diff.

- For certified types, change the [pack](packages/workflow-studio-server/src/workflow_studio_server/packs) first. Run `.venv/bin/python scripts/build_certified_types.py` for reserved-ID definitions and `.venv/bin/python scripts/build_type_parity.py` for the shared contract fixture.
- For starter examples see [pricing](scripts/generate_pricing_starter.py), [supplier](scripts/generate_supplier_onboarding_starter.py) and [sales movers](scripts/generate_sales_movers_review_starter.py). Inspect each generator's help before writing. Run `make check` to compare examples with source.
- For client code, regenerate the tracked output with `studio-ui/node_modules/.bin/tsc -p packages/workflow-studio-client --noEmitOnError`. Review removed or renamed exports too. `make test-sdk` detects stale files.
- For API and guide pages, edit the routes or [guide Markdown](docs/guides). Use `make build` to produce fresh output. The [SDK builder](scripts/build_sdk.py) checks these pages during packaging.

## Dependencies and style

Use typed Python, strict TypeScript, existing component patterns and descriptive public errors. Format changed Python files with `.venv/bin/ruff format` followed by their paths. Use the UI's pinned Prettier on changed UI files. Preserve accessibility labels and the distinction between source evidence and proposed text.

For Python, change the owning `pyproject.toml` and resolve with `uv lock` from the root. For UI changes update `studio-ui/package.json` and run `npm install --package-lock-only --ignore-scripts --no-audit --no-fund` inside `studio-ui`. Review transitive changes and [third-party notices](THIRD_PARTY.md), then repeat setup, build and applicable checks. Avoid unrelated dependency upgrades.
