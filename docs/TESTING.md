# Test a change or accept a checkout

Start with [setup and build](../README.md#build-locally) in the repository root. Use synthetic data. All commands here run locally. Keep output containing access codes or local paths private.

## First VM run

1. Match the supplied commit and require an initially clean checkout. Record `make doctor` output. Run `make setup` and `make build` if still needed.
2. Run `make test-integration`. The [shared selection](../scripts/vm/integration.sh) requires 745 passing tests with zero skips. The [pricing runner](../scripts/pricing_v2_cases.py) must report 43/43 for both the local corpus and the activated release. Investigate a count change before updating the expectation.
3. Run `make check`. Require clean static checks, documentation links and generated contracts.
4. Put standalone Bicep CLI 0.49.2 on PATH and run `make azure-validate`. Expect 23 templates compiled without diagnostics and matching parameters for both `sandbox` and `vm`. This uses fictional examples and makes no Azure calls.
5. Set `STUDIO_BROWSER_EXECUTABLE` to the absolute path of a native Chrome or Chromium executable. On WSL2 use a Linux browser. Run `.venv/bin/python scripts/vm/keyboard.py`. Require a successful headless Access journey and the port closure message.

If a tool is missing, mark that check pending and continue independent checks. Report the commit, tool versions, totals, missing prerequisites and any retained resources. Run `git status --short` again. Keep evidence outside Git.

## Pick checks for the change

Use `.venv/bin/python -m pytest -q studio_tests/test_invoice_journey.py` as a pattern for one Python file. Use `node --test studio-ui/tests/paging-recovery.test.mjs` for one UI file. Add `make check` to the relevant row below.

| Change | Start with | Then prove |
|---|---|---|
| Docs, setup or generators | [Layout](../studio_tests/test_document_layout.py), [links](../studio_tests/test_doc_links.py) and [guide content](../studio_tests/test_guides_content.py) | Rebuild packaged pages with `make build` and follow changed commands in a clean clone. |
| UI or accessibility | `make test-ui` and the affected [browser journey](../studio-ui/tests) | Keyboard navigation, loading, empty and refusal states, delayed replies and a role change. |
| HTTP, identity or scope | [Entry points](../studio_tests/test_authoring_entry_points.py) and [content access](../studio_tests/test_content_access.py) | Allowed and refused API calls, role separation and stale sessions. |
| Type, rule, broker or review | [Invoice journey](../studio_tests/test_invoice_journey.py), [pricing results](../studio_tests/test_pricing_result_contract.py) and `make test-integration` | Boundary cases, old releases, unavailable sources, correct approval and empty return. |
| Recovery or storage | [Request commit](../studio_tests/test_typed_request_commit.py), [scheduler](../studio_tests/test_schedule_progress.py) and [pricing recovery](../studio_tests/test_pricing_operation_upgrade.py) | Restart, retry, concurrent progress, retained keys and the separate PostgreSQL contract. |
| SDK, wire format or generated worker | `make test-sdk` | Compare compiled and tracked output. Exercise both languages and installed consumers for any changed public contract. |
| Platform or delivery | `make azure-validate` and `make test-integration` | Review both [configuration plans](CONFIGURATION.md) and identify remaining tenant checks. |

## Wider local checks

After setup, use `make verify` for a build, static checks, UI tests, SDK tests, VM checks, template validation, the keyboard journey and the default Python suite. Allow time for several thousand tests. Bicep and a browser are required. Run `make test` alone for the default Python suite. Its [test guard](../conftest.py) blocks sockets, DNS and child processes. Use the dedicated browser, packaging and storage runners for work requiring them.

For storage changes run `.venv/bin/python pipelines/scripts/storage_check.py` separately as a non-root user on an isolated machine with PostgreSQL 16 tools (`initdb`, `postgres` and `psql`) and OpenSSL on PATH. The [storage runner](../pipelines/scripts/storage_check.py) creates a disposable loopback cluster and stops it after testing. Never point it at a shared database.

The [release gate](reference/running-the-gate.md) separately requires trusted history, archived upgrade inputs and packaging tools. A shallow clone alone cannot supply that evidence. A local pass also leaves human and hosted checks open. Follow the [demo](DEMO.md) in separate role profiles. For an authorized tenant exercise follow [Azure setup](AZURE-SETUP.md) to verify actual identity, networking, jobs, telemetry, recovery and rollback.

## Troubleshooting

- **Setup cannot find Python or a package.** Use the exact interpreter in `.python-version`. Downloads of Python are disabled. Confirm the approved mirror or offline cache includes native packages for this OS and CPU. Keep the lockfiles intact.
- **UI is missing or stale.** Run `make build` and restart Studio. Open the printed loopback origin. Vite on port 5173 proxies to 8787 and is a separate origin.
- **Port in use.** Leave the existing listener alone. Choose an unused port with `make dev PORT=8890`.
- **Browser cannot start.** Check the executable path, execute permission and native libraries. Re-run the keyboard check and verify the port closed.
- **Store refuses to open.** Preserve the database and anchor journal. Check writer ownership and the original key provider against [configuration](CONFIGURATION.md). Use a fresh disposable workspace for unrelated work.
